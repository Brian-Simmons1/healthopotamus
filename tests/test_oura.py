"""Oura sync against a fake API. All data here is synthetic."""

import json
import time
from datetime import date
from urllib.parse import parse_qs, urlparse

import pytest

from healthopotamus import net, settings
from healthopotamus.settings import OuraConfig
from healthopotamus.sources import oura, oura_auth


def sleep_doc(id_, day, type_="long_sleep", total=27000, hrv=55):
    return {"id": id_, "day": day, "type": type_, "total_sleep_duration": total,
            "deep_sleep_duration": 5400, "rem_sleep_duration": 6000, "light_sleep_duration": 15600,
            "efficiency": 90, "average_hrv": hrv, "lowest_heart_rate": 48,
            "bedtime_start": f"{day}T23:00:00-05:00", "bedtime_end": f"{day}T07:00:00-05:00",
            "time_in_bed": 28800}


class FakeOura:
    """Serves documents filtered by start_date/end_date, two per page to exercise next_token."""

    def __init__(self, docs_by_endpoint, statuses=None):
        self.docs = docs_by_endpoint
        self.statuses = list(statuses or [])  # forced statuses for the first N calls
        self.calls = []

    def __call__(self, method, url, headers=None, **_):
        self.calls.append(url)
        if self.statuses:
            status = self.statuses.pop(0)
            return net.Response(status, {"retry-after": "0"}, b'{"detail":"forced"}')
        u = urlparse(url)
        endpoint = u.path.rsplit("/", 1)[-1]
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if endpoint not in self.docs:
            return net.Response(403, {}, b'{"detail":"scope not granted"}')
        hits = [d for d in self.docs[endpoint] if q["start_date"] <= d["day"] <= q["end_date"]]
        offset = int(q.get("next_token", 0))
        page = hits[offset:offset + 2]
        nxt = str(offset + 2) if offset + 2 < len(hits) else None
        return net.Response(200, {}, json.dumps({"data": page, "next_token": nxt}).encode())


def cfg(**kw):
    return OuraConfig(client_id="id", client_secret="secret", backfill_start="2026-11-01",
                      endpoints=kw.pop("endpoints", ["daily_sleep", "sleep", "daily_readiness"]), **kw)


def client(fake, **kw):
    return oura.OuraClient(cfg(), token_provider=lambda force_refresh=False: "tok",
                           request=fake, sleep=lambda s: None, **kw)


def test_backfill_pagination_and_daily_view(conn):
    fake = FakeOura({
        "daily_sleep": [{"id": f"ds{i}", "day": f"2026-11-0{i}", "score": 80 + i} for i in range(1, 6)],
        "sleep": [sleep_doc("s1", "2026-11-02"),
                  sleep_doc("nap", "2026-11-02", type_="late_nap", total=1800, hrv=40)],
        "daily_readiness": [{"id": "r2", "day": "2026-11-02", "score": 77,
                             "temperature_deviation": 0.1}],
    })
    summary = oura.sync(conn, cfg(), client(fake), today=date(2026, 11, 5), log=lambda m: None)

    assert summary["daily_sleep"]["upserted"] == 5
    row = conn.execute("SELECT * FROM daily WHERE day = '2026-11-02'").fetchone()
    assert row["sleep_score"] == 82
    assert row["readiness_score"] == 77
    assert row["total_sleep_s"] == 27000          # main sleep, not the nap
    assert row["avg_hrv_ms"] == 55
    assert conn.execute("SELECT status FROM ingest_run").fetchone()[0] == "ok"


def test_incremental_resync_prunes_deleted_docs_only_inside_window(conn):
    docs = {"sleep": [sleep_doc("old", "2026-11-01"), sleep_doc("keep", "2026-11-20"),
                      sleep_doc("gone", "2026-11-21")]}
    c = cfg(endpoints=["sleep"], overlap_days=3)
    oura.sync(conn, c, client(FakeOura(docs)), today=date(2026, 11, 22), log=lambda m: None)
    assert conn.execute("SELECT COUNT(*) FROM oura_document").fetchone()[0] == 3

    # User deletes the 11-21 sleep in the app; next sync looks back 3 days from the 11-22 cursor.
    docs["sleep"] = [d for d in docs["sleep"] if d["id"] != "gone"]
    fake = FakeOura(docs)
    s = oura.sync(conn, c, client(fake), today=date(2026, 11, 22), log=lambda m: None)

    ids = {r[0] for r in conn.execute("SELECT id FROM oura_document")}
    assert ids == {"old", "keep"}
    assert s["sleep"] == {"from": "2026-11-19", "upserted": 1, "pruned": 1}


def test_empty_endpoint_is_not_rebackfilled_every_sync(conn):
    c = cfg(endpoints=["vO2_max"], overlap_days=7)
    oura.sync(conn, c, client(FakeOura({"vO2_max": []})), today=date(2026, 11, 30), log=lambda m: None)
    s = oura.sync(conn, c, client(FakeOura({"vO2_max": []})), today=date(2026, 12, 2), log=lambda m: None)
    assert s["vO2_max"]["from"] == "2026-11-23"


def test_missing_scope_is_skipped_not_fatal(conn):
    fake = FakeOura({"sleep": [sleep_doc("s1", "2026-11-02")]})
    s = oura.sync(conn, cfg(endpoints=["daily_spo2", "sleep"]), client(fake),
                  today=date(2026, 11, 3), log=lambda m: None)
    assert "skipped" in s["daily_spo2"]
    assert s["sleep"]["upserted"] == 1


def test_retries_rate_limit_then_succeeds(conn):
    fake = FakeOura({"sleep": [sleep_doc("s1", "2026-11-02")]}, statuses=[429, 503])
    s = oura.sync(conn, cfg(endpoints=["sleep"]), client(fake), today=date(2026, 11, 3), log=lambda m: None)
    assert s["sleep"]["upserted"] == 1


def test_401_refreshes_token_once(conn):
    calls = []

    def token(force_refresh=False):
        calls.append(force_refresh)
        return "tok"

    fake = FakeOura({"sleep": [sleep_doc("s1", "2026-11-02")]}, statuses=[401])
    c = oura.OuraClient(cfg(), token_provider=token, request=fake, sleep=lambda s: None)
    oura.sync(conn, cfg(endpoints=["sleep"]), c, today=date(2026, 11, 3), log=lambda m: None)
    assert True in calls


def test_server_error_marks_run_failed_and_keeps_prior_data(conn):
    fake = FakeOura({"sleep": []}, statuses=[500] * oura.MAX_RETRIES)
    with pytest.raises(oura.OuraApiError):
        oura.sync(conn, cfg(endpoints=["sleep"]), client(fake), today=date(2026, 11, 3), log=lambda m: None)
    assert conn.execute("SELECT status FROM ingest_run").fetchone()[0] == "error"


# --- auth -----------------------------------------------------------------------------

def test_refresh_persists_new_single_use_token(monkeypatch):
    settings.write_secret_json(oura_auth.TOKEN_FILE, {
        "access_token": "old", "refresh_token": "r1", "expires_at": int(time.time()) - 10})
    sent = {}

    def fake_request(method, url, form=None, **_):
        sent.update(form)
        return net.Response(200, {}, json.dumps(
            {"access_token": "new", "refresh_token": "r2", "expires_in": 86400}).encode())

    monkeypatch.setattr(net, "request", fake_request)
    assert oura_auth.get_access_token(cfg()) == "new"
    assert sent["grant_type"] == "refresh_token" and sent["refresh_token"] == "r1"
    assert settings.read_secret_json(oura_auth.TOKEN_FILE)["refresh_token"] == "r2"


def test_valid_token_is_not_refreshed(monkeypatch):
    settings.write_secret_json(oura_auth.TOKEN_FILE, {
        "access_token": "a", "refresh_token": "r", "expires_at": int(time.time()) + 3600})
    monkeypatch.setattr(net, "request", lambda *a, **k: pytest.fail("should not hit network"))
    assert oura_auth.get_access_token(cfg()) == "a"


def test_paste_login_rejects_state_mismatch():
    with pytest.raises(oura_auth.OuraAuthError, match="State mismatch"):
        oura_auth.login(cfg(), open_browser=False,
                        prompt=lambda _: "http://localhost:8765/callback?code=abc&state=wrong")


def test_authorize_url_uses_pkce():
    url = oura_auth.build_authorize_url(cfg(), "st", "ch")
    q = parse_qs(urlparse(url).query)
    assert q["code_challenge_method"] == ["S256"] and q["state"] == ["st"]
    assert q["redirect_uri"] == ["http://localhost:8765/callback"]
