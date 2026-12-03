"""Oura API v2 → oura_document.

Sync strategy, per endpoint:
  * empty table      → backfill from config `backfill_start`
  * otherwise        → from (latest stored day − overlap_days), since Oura revises recent days
  * fetch in 90-day windows, following `next_token` pagination
  * after a window is fully fetched, delete stored docs in that window that Oura no longer
    returns (e.g. a nap you deleted in the app). Windows are fetched with a 1-day pad on each
    side and only the inner range is pruned, so date-boundary quirks can't delete good data.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, timedelta
from typing import Callable, Iterator

from healthopotamus import db, net
from healthopotamus.settings import OuraConfig
from healthopotamus.sources import oura_auth

API_BASE = "https://api.ouraring.com/v2/usercollection"
WINDOW_DAYS = 90
MAX_RETRIES = 5


class OuraApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"Oura API {status}: {message}")
        self.status = status


class OuraClient:
    def __init__(self, cfg: OuraConfig,
                 token_provider: Callable[..., str] | None = None,
                 request: Callable[..., net.Response] = net.request,
                 sleep: Callable[[float], None] = time.sleep):
        self.cfg = cfg
        self._token = token_provider or (lambda force_refresh=False: oura_auth.get_access_token(cfg, force_refresh=force_refresh))
        self._request = request
        self._sleep = sleep

    def documents(self, endpoint: str, start: date, end: date) -> Iterator[dict]:
        """Yield every document for [start, end] across all pages."""
        params = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        while True:
            body = self._get(endpoint, params)
            yield from body.get("data", [])
            nxt = body.get("next_token")
            if not nxt:
                return
            params = {**params, "next_token": nxt}

    def _get(self, endpoint: str, params: dict) -> dict:
        from urllib.parse import urlencode
        url = f"{API_BASE}/{endpoint}?{urlencode(params)}"
        refreshed = False
        for attempt in range(MAX_RETRIES):
            r = self._request("GET", url, headers={"Authorization": f"Bearer {self._token(force_refresh=False)}"})
            if r.status == 200:
                return r.json()
            if r.status == 401 and not refreshed:
                self._token(force_refresh=True)
                refreshed = True
                continue
            if r.status == 429 or r.status >= 500:
                wait = float(r.headers.get("retry-after") or min(2 ** attempt * 5, 120))
                self._sleep(wait)
                continue
            raise OuraApiError(r.status, r.body[:300].decode("utf-8", "replace"))
        raise OuraApiError(r.status, f"giving up after {MAX_RETRIES} attempts")


def doc_day(doc: dict) -> str | None:
    for key in ("day", "start_day"):
        if doc.get(key):
            return str(doc[key])[:10]
    for key in ("start_datetime", "timestamp", "start_time"):
        if doc.get(key):
            return str(doc[key])[:10]
    return None


def sync(conn: sqlite3.Connection, cfg: OuraConfig, client: OuraClient | None = None, *,
         full: bool = False, today: date | None = None,
         log: Callable[[str], None] = print) -> dict:
    client = client or OuraClient(cfg)
    today = today or date.today()
    run_id = conn.execute(
        "INSERT INTO ingest_run (source, started_at) VALUES ('oura', ?)", (db.now_utc(),)
    ).lastrowid
    conn.commit()

    summary: dict[str, dict] = {}
    try:
        for endpoint in cfg.endpoints:
            try:
                summary[endpoint] = _sync_endpoint(conn, client, cfg, endpoint, full=full, today=today)
            except OuraApiError as e:
                # 403 = scope not granted or no Oura membership for this data type. Skip, don't fail.
                if e.status in (403, 404):
                    summary[endpoint] = {"skipped": str(e)}
                else:
                    raise
            s = summary[endpoint]
            log(f"  {endpoint:<26} " + (f"skipped ({s['skipped'][:60]})" if "skipped" in s
                                       else f"{s['upserted']:>5} docs, {s['pruned']} pruned, from {s['from']}"))
        status, detail = "ok", summary
    except Exception as e:
        status, detail = "error", {**summary, "error": repr(e)}
        raise
    finally:
        conn.execute(
            "UPDATE ingest_run SET finished_at = ?, status = ?, detail = ? WHERE id = ?",
            (db.now_utc(), status, json.dumps(detail), run_id),
        )
        conn.commit()
    return summary


def _sync_endpoint(conn, client: OuraClient, cfg: OuraConfig, endpoint: str, *,
                   full: bool, today: date) -> dict:
    latest = None
    if not full:
        # Prefer the recorded cursor; fall back to the newest stored doc (pre-0002 databases).
        latest = conn.execute(
            "SELECT synced_through FROM sync_state WHERE source = 'oura' AND key = ?", (endpoint,)
        ).fetchone()
        latest = latest[0] if latest else conn.execute(
            "SELECT MAX(day) FROM oura_document WHERE endpoint = ?", (endpoint,)
        ).fetchone()[0]
    if latest:
        start = date.fromisoformat(latest) - timedelta(days=cfg.overlap_days)
    else:
        start = date.fromisoformat(cfg.backfill_start)
    end = today  # inclusive

    upserted = pruned = 0
    ws = start
    while ws <= end:
        we = min(ws + timedelta(days=WINDOW_DAYS - 1), end)
        seen: list[str] = []
        fetched_at = db.now_utc()
        for doc in client.documents(endpoint, ws - timedelta(days=1), we + timedelta(days=1)):
            conn.execute(
                """INSERT INTO oura_document (endpoint, id, day, data, fetched_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (endpoint, id) DO UPDATE SET
                       day = excluded.day, data = excluded.data, fetched_at = excluded.fetched_at""",
                (endpoint, doc["id"], doc_day(doc), json.dumps(doc, separators=(",", ":")), fetched_at),
            )
            seen.append(doc["id"])
            upserted += 1
        # Prune only the inner window, and only now that every page arrived.
        placeholders = ",".join("?" * len(seen)) or "''"
        pruned += conn.execute(
            f"""DELETE FROM oura_document
                WHERE endpoint = ? AND day BETWEEN ? AND ? AND id NOT IN ({placeholders})""",
            (endpoint, ws.isoformat(), we.isoformat(), *seen),
        ).rowcount
        conn.commit()
        ws = we + timedelta(days=1)

    conn.execute(
        """INSERT INTO sync_state (source, key, synced_through, updated_at) VALUES ('oura', ?, ?, ?)
           ON CONFLICT (source, key) DO UPDATE SET
               synced_through = excluded.synced_through, updated_at = excluded.updated_at""",
        (endpoint, end.isoformat(), db.now_utc()),
    )
    conn.commit()
    return {"from": start.isoformat(), "upserted": upserted, "pruned": pruned}
