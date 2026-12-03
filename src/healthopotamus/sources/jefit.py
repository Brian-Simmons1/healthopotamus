"""Jefit Open Training API → jefit_session / jefit_exercise / jefit_day.

Guide: https://www.jefit.com/open-training-api.txt  (beta; needs Jefit Elite; read-only token is enough)

Things the guide doesn't say, verified against a live account (2026-12-02):
  * /v2/user/sessions takes `startDate` / `endDate` as UNIX SECONDS. ISO dates, snake_case
    names, or no dates at all return `200` with an EMPTY list, not an error, so we check
    the parameters ourselves instead of trusting an empty result.
  * Sessions are not paginated: years of history come back in one response. We still fetch
    one year per request to keep responses bounded.
  * The exercise library is ~1-1.5k entries; it is paged with limit/offset.

Sync, like Oura: backfill from `backfill_start`, then re-fetch the last `overlap_days`
(sessions get edited after the fact), and prune sessions deleted in Jefit inside the
re-fetched window. Weights stay in pounds as the API sends them; views derive kg.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Callable
from urllib.parse import urlencode

from healthopotamus import db, net
from healthopotamus.settings import JefitConfig

API_BASE = "https://www.jefit.com/api/v2"
WINDOW_DAYS = 366
EXERCISE_PAGE = 500
MAX_RETRIES = 4

# Jefit body parts → push/pull/legs. Used for sessions not linked to a routine day.
BODY_PART_CATEGORY = {
    "chest": "push", "shoulders": "push", "triceps": "push",
    "back": "pull", "biceps": "pull", "forearms": "pull",
    "upper_legs": "legs", "lower_legs": "legs", "glutes": "legs",
}
# Keywords in a routine day's name, checked in order ("Push (full gym)" is push, not full body).
NAME_KEYWORDS = [
    ("push", "push"), ("pull", "pull"), ("leg", "legs"),
    ("upper", "upper"), ("lower", "lower"), ("full body", "full_body"), ("cardio", "cardio"),
]


class JefitApiError(RuntimeError):
    def __init__(self, status: int, code: str | None, message: str):
        hint = {
            "entitlement_required": " Your Jefit Elite subscription appears to have lapsed; the API needs Elite.",
            "invalid_token": " The token is invalid, expired or revoked; create a new one on the Jefit tokens page.",
        }.get(code or "", "")
        super().__init__(f"Jefit API {status} {code or ''}: {message}{hint}".strip())
        self.status, self.code = status, code


class JefitClient:
    def __init__(self, cfg: JefitConfig,
                 request: Callable[..., net.Response] = net.request,
                 sleep: Callable[[float], None] = time.sleep):
        if not cfg.token:
            raise JefitApiError(0, "no_token", "No Jefit token configured. Add [jefit] token = \"jfit_pat_...\" "
                                "to config.toml (or set JEFIT_TOKEN).")
        self._auth = {"Authorization": f"Bearer {cfg.token}"}
        self._request = request
        self._sleep = sleep

    def get(self, path: str, params: dict | None = None):
        url = f"{API_BASE}{path}" + (f"?{urlencode(params)}" if params else "")
        server_retry = False
        for _ in range(MAX_RETRIES):
            r = self._request("GET", url, headers=self._auth)
            if r.status == 200:
                return r.json()
            if r.status == 429:
                self._sleep(float(r.headers.get("retry-after") or 30))
                continue
            if r.status >= 500 and not server_retry:   # guide: retry a 5xx at most once
                server_retry = True
                self._sleep(5)
                continue
            code, msg = _error(r)
            raise JefitApiError(r.status, code, msg)
        raise JefitApiError(r.status, None, f"giving up after {MAX_RETRIES} attempts")

    def sessions(self, start: datetime, end: datetime) -> list[dict]:
        """Sessions starting in [start, end). Datetimes are local; API wants unix seconds."""
        return self.get("/user/sessions", {"startDate": int(start.timestamp()),
                                           "endDate": int(end.timestamp())})["data"]

    def exercises(self) -> list[dict]:
        out, offset = [], 0
        while True:
            page = self.get("/exercises", {"select": "id,local_id,name,body_parts,input_format,double_entered_weight,unilateral",
                                           "limit": EXERCISE_PAGE, "offset": offset})["data"]
            out.extend(page)
            if len(page) < EXERCISE_PAGE:
                break
            offset += EXERCISE_PAGE
        # Custom exercises are in the list above too, but fetch them directly to be sure.
        seen = {e["id"] for e in out}
        out.extend(e for e in self.get("/user/exercises")["data"] if e["id"] not in seen)
        return out

    def routine_days(self) -> list[dict]:
        rows = []
        for r in self.get("/user/routines", {"expand": "routine.day"})["data"]:
            for d in r.get("days") or []:
                rows.append({"id": d["id"], "name": (d.get("name") or "").strip(),
                             "routine_id": r["id"], "routine_name": r.get("name")})
        return rows


def _error(r: net.Response) -> tuple[str | None, str]:
    try:
        b = r.json()
    except Exception:
        return None, r.body[:200].decode("utf-8", "replace") or "(empty body)"
    if isinstance(b, dict) and b.get("errors"):
        b = b["errors"][0]
    if isinstance(b, dict):
        return b.get("error"), b.get("message", "")
    return None, str(b)[:200]


# --- categorisation ----------------------------------------------------------------------

def categorize(session: dict, day_name: str | None, body_parts: dict[str, str | None],
               overrides: dict[str, str]) -> tuple[str, str]:
    """Return (category, source) for one session."""
    if day_name:
        key = day_name.strip().lower()
        for name, cat in overrides.items():
            if name.strip().lower() == key:
                return cat, "config"
        for kw, cat in NAME_KEYWORDS:
            if kw in key:
                return cat, "day_name"

    # No usable day name: go by what was trained, weighted by working sets.
    counts: Counter[str] = Counter()
    cardio = 0
    for log in session.get("logs", []):
        n = sum(1 for s in log.get("log_sets", []) if s.get("type") != "warm-up") or 1
        if log.get("record_type") == "cardio":
            cardio += n
            continue
        cat = BODY_PART_CATEGORY.get(body_parts.get(log.get("exercise_id")) or "")
        if cat:
            counts[cat] += n
    total = sum(counts.values())
    if not total:
        return ("cardio" if cardio else "other"), "body_parts"
    top, n = counts.most_common(1)[0]
    if n / total >= 0.6:
        return top, "body_parts"
    if counts["legs"] / total < 0.2:
        return "upper", "body_parts"
    return "mixed", "body_parts"


# --- sync --------------------------------------------------------------------------------

def sync(conn: sqlite3.Connection, cfg: JefitConfig, client: JefitClient | None = None, *,
         full: bool = False, today: date | None = None, log: Callable[[str], None] = print) -> dict:
    client = client or JefitClient(cfg)
    today = today or date.today()
    run_id = conn.execute("INSERT INTO ingest_run (source, started_at) VALUES ('jefit', ?)",
                          (db.now_utc(),)).lastrowid
    conn.commit()
    summary: dict = {}
    status = "error"
    try:
        cursor = None if full else conn.execute(
            "SELECT synced_through FROM sync_state WHERE source = 'jefit' AND key = 'sessions'").fetchone()
        start = (date.fromisoformat(cursor[0]) - timedelta(days=cfg.overlap_days)) if cursor \
            else date.fromisoformat(cfg.backfill_start)

        upserted = pruned = 0
        ws = start
        while ws <= today:
            we = min(ws + timedelta(days=WINDOW_DAYS - 1), today)
            fetched_at = db.now_utc()
            # Local midnight to local midnight after `we`; endDate is exclusive.
            sessions = client.sessions(datetime.combine(ws, datetime.min.time()),
                                       datetime.combine(we + timedelta(days=1), datetime.min.time()))
            seen = []
            for s in sessions:
                started = datetime.fromtimestamp(s["date"])
                conn.execute(
                    """INSERT INTO jefit_session (local_id, day, started_at, day_id, data, fetched_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (local_id) DO UPDATE SET day = excluded.day,
                           started_at = excluded.started_at, day_id = excluded.day_id,
                           data = excluded.data, fetched_at = excluded.fetched_at""",
                    (s["local_id"], started.date().isoformat(), started.isoformat(timespec="seconds"),
                     s.get("day_id"), json.dumps(s, separators=(",", ":")), fetched_at),
                )
                seen.append(s["local_id"])
            ph = ",".join("?" * len(seen)) or "NULL"
            pruned += conn.execute(
                f"DELETE FROM jefit_session WHERE day BETWEEN ? AND ? AND local_id NOT IN ({ph})",
                (ws.isoformat(), we.isoformat(), *seen)).rowcount
            upserted += len(seen)
            conn.commit()
            ws = we + timedelta(days=1)

        conn.execute(
            """INSERT INTO sync_state (source, key, synced_through, updated_at) VALUES ('jefit', 'sessions', ?, ?)
               ON CONFLICT (source, key) DO UPDATE SET synced_through = excluded.synced_through,
                   updated_at = excluded.updated_at""", (today.isoformat(), db.now_utc()))
        conn.commit()
        summary["sessions"] = {"from": start.isoformat(), "upserted": upserted, "pruned": pruned}
        log(f"  {'sessions':<26} {upserted:>5} workouts, {pruned} pruned, from {start.isoformat()}")

        summary["exercises"] = _refresh_exercises(conn, client, force=full)
        summary["days"] = _refresh_days(conn, client)
        summary["categorized"] = recategorize(conn, cfg)
        log(f"  {'exercises / days':<26} {summary['exercises']} / {summary['days']} refreshed; "
            f"{summary['categorized']} workouts categorised")
        status = "ok"
    except Exception as e:
        summary["error"] = repr(e)
        raise
    finally:
        conn.execute("UPDATE ingest_run SET finished_at = ?, status = ?, detail = ? WHERE id = ?",
                     (db.now_utc(), status, json.dumps(summary), run_id))
        conn.commit()
    return summary


def _refresh_exercises(conn, client: JefitClient, *, force: bool) -> int:
    """Fetch the catalogue only when a session references an exercise we can't name."""
    missing = conn.execute(
        """SELECT COUNT(*) FROM (SELECT DISTINCT json_extract(l.value, '$.exercise_id') AS id
                                 FROM jefit_session s, json_each(s.data, '$.logs') l)
           WHERE id NOT IN (SELECT id FROM jefit_exercise WHERE double_entered_weight IS NOT NULL)"""
    ).fetchone()[0]
    if not (missing or force):
        return 0
    now = db.now_utc()
    rows = client.exercises()
    conn.executemany(
        """INSERT INTO jefit_exercise (id, local_id, name, body_parts, input_format,
                                      double_entered_weight, unilateral, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT (id) DO UPDATE SET local_id = excluded.local_id, name = excluded.name,
               body_parts = excluded.body_parts, input_format = excluded.input_format,
               double_entered_weight = excluded.double_entered_weight,
               unilateral = excluded.unilateral, fetched_at = excluded.fetched_at""",
        [(e["id"], e.get("local_id"), (e.get("name") or "").strip(), json.dumps(e.get("body_parts") or []),
          e.get("input_format"), _int(e.get("double_entered_weight")), _int(e.get("unilateral")), now)
         for e in rows])
    conn.commit()
    return len(rows)


def _int(v) -> int:
    """Jefit sends some flags as digit strings ("1"), some as booleans."""
    if isinstance(v, str):
        return int(v) if v.strip().isdigit() else 0
    return int(bool(v))


def _refresh_days(conn, client: JefitClient) -> int:
    now = db.now_utc()
    rows = client.routine_days()
    conn.executemany(
        """INSERT INTO jefit_day (id, name, routine_id, routine_name, fetched_at) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (id) DO UPDATE SET name = excluded.name, routine_id = excluded.routine_id,
               routine_name = excluded.routine_name, fetched_at = excluded.fetched_at""",
        [(d["id"], d["name"], d["routine_id"], d["routine_name"], now) for d in rows])
    conn.commit()
    return len(rows)


def recategorize(conn, cfg: JefitConfig) -> int:
    """(Re)compute every session's category. Cheap, and picks up config/name changes."""
    body = {r[0]: json.loads(r[1] or "[]")[0] if json.loads(r[1] or "[]") else None
            for r in conn.execute("SELECT id, body_parts FROM jefit_exercise")}
    days = dict(conn.execute("SELECT id, name FROM jefit_day"))
    updates = []
    for local_id, day_id, data in conn.execute("SELECT local_id, day_id, data FROM jefit_session"):
        cat, src = categorize(json.loads(data), days.get(day_id), body, cfg.categories)
        updates.append((cat, src, local_id))
    conn.executemany("UPDATE jefit_session SET category = ?, category_source = ? WHERE local_id = ?", updates)
    conn.commit()
    return len(updates)
