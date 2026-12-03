"""Synthetic demo data."""

import json
from datetime import date

import pytest

from healthopotamus import demo, query


def test_demo_fills_every_view(conn):
    counts = demo.generate(conn, end=date(2026, 6, 30), days=90, seed=1)
    assert counts["days"] == 90 and counts["workouts"] > 60
    assert demo.is_demo(conn)
    for view in ("daily", "oura_daily", "jefit_workout", "jefit_set", "training_day", "nutrition_day", "body_day"):
        assert conn.execute(f"SELECT COUNT(*) FROM {view}").fetchone()[0] > 0, view
    d = conn.execute("SELECT COUNT(*) FROM daily WHERE sleep_score IS NOT NULL AND workouts IS NOT NULL "
                     "AND weight_lb IS NOT NULL").fetchone()[0]
    assert d > 20
    assert {r[0] for r in conn.execute("SELECT DISTINCT category FROM jefit_session")} == {"push", "pull", "legs"}
    assert query.describe_data(conn)["sources"]["jefit (workouts)"]["rows"] == counts["workouts"]


def test_demo_is_deterministic_and_regenerates(conn):
    demo.generate(conn, end=date(2026, 6, 30), days=30, seed=7)
    first = conn.execute("SELECT data FROM oura_document WHERE endpoint='sleep' ORDER BY day").fetchall()
    demo.generate(conn, end=date(2026, 6, 30), days=30, seed=7)   # re-running over a demo db is allowed
    again = conn.execute("SELECT data FROM oura_document WHERE endpoint='sleep' ORDER BY day").fetchall()
    assert [r[0] for r in first] == [r[0] for r in again]
    assert conn.execute("SELECT COUNT(*) FROM oura_document WHERE endpoint='sleep'").fetchone()[0] == 30


def test_demo_refuses_real_data(conn):
    conn.execute("INSERT INTO oura_document VALUES ('daily_sleep','x','2026-01-01',?, 'now')",
                 (json.dumps({"id": "x", "day": "2026-01-01", "score": 80}),))
    with pytest.raises(demo.DemoRefused):
        demo.generate(conn, days=10)
    assert conn.execute("SELECT COUNT(*) FROM oura_document").fetchone()[0] == 1   # untouched
