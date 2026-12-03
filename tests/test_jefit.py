"""Jefit sync against a fake Open Training API. All data is synthetic."""

import json
from datetime import date, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from healthopotamus import net
from healthopotamus.settings import JefitConfig
from healthopotamus.sources import jefit

BENCH, ROW, SQUAT, RUN, CURL = "d_000000000002", "d_000000000010", "d_000000000020", "d_000000000099", "d_000000000277"
CABLE1 = "d_000000000300"
EXERCISES = [
    {"id": BENCH, "local_id": BENCH, "name": "Barbell Bench Press", "body_parts": ["chest", "triceps"], "input_format": "weight_and_reps"},
    {"id": ROW, "local_id": ROW, "name": "Barbell Row", "body_parts": ["back"], "input_format": "weight_and_reps"},
    {"id": SQUAT, "local_id": SQUAT, "name": "Squat", "body_parts": ["upper_legs"], "input_format": "weight_and_reps"},
    {"id": RUN, "local_id": RUN, "name": "Treadmill", "body_parts": ["cardio"], "input_format": "cardio"},
    {"id": CURL, "local_id": CURL, "name": "Dumbbell One-Arm Preacher Curl", "body_parts": ["biceps"],
     "input_format": "weight_and_reps", "double_entered_weight": "1", "unilateral": True},
    {"id": CABLE1, "local_id": CABLE1, "name": "Cable One-Arm Seated Row", "body_parts": ["back"],
     "input_format": "weight_and_reps", "double_entered_weight": "0", "unilateral": True},
]
ROUTINES = [{"id": "u_1", "name": "PPL", "days": [
    {"id": "u_push", "name": "Push (full gym) "}, {"id": "u_legs", "name": "Legs"}, {"id": "u_odd", "name": "Arms & Abs"}]}]


def ts(day: str, hour=10) -> int:
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:00:00").timestamp())


def log(ex, sets, record_type="weight_and_reps"):
    return {"local_id": hash((ex, ts("2026-01-01"), len(sets))) & 0xFFFF, "exercise_id": ex,
            "record_type": record_type, "log_sets": sets}


def wsets(*pairs, warmup=None):
    out = [{"index": 0, "type": "warm-up", "weight": warmup[0], "reps": warmup[1]}] if warmup else []
    out += [{"index": i + len(out), "type": "default", "weight": w, "reps": r} for i, (w, r) in enumerate(pairs)]
    return out


def session(local_id, day, logs, day_id=None, hour=10):
    return {"id": local_id * 100, "local_id": local_id, "date": ts(day, hour), "day_id": day_id,
            "total_time": 4200, "workout_time": 1800, "rest_time": 1200, "exercise_count": len(logs),
            "records_broken": 0, "logs": logs}


class FakeJefit:
    def __init__(self, sessions):
        self.sessions = sessions
        self.calls = []

    def __call__(self, method, url, headers=None, **_):
        assert method == "GET", "sync must never write to Jefit"
        assert headers["Authorization"] == "Bearer jfit_pat_test"
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.calls.append((u.path, q))
        path = u.path.removeprefix("/api/v2")
        if path == "/user/sessions":
            # Real API: anything but unix-second startDate/endDate silently returns [].
            try:
                lo, hi = int(q["startDate"]), int(q["endDate"])
            except (KeyError, ValueError):
                return self._ok([])
            return self._ok([s for s in self.sessions if lo <= s["date"] < hi])
        if path == "/exercises":
            off, lim = int(q["offset"]), int(q["limit"])
            return self._ok(EXERCISES[off:off + lim])
        if path == "/user/exercises":
            return self._ok([])
        if path == "/user/routines":
            return self._ok(ROUTINES)
        return net.Response(404, {}, b'{"error":"not_found","message":"?"}')

    @staticmethod
    def _ok(data):
        return net.Response(200, {}, json.dumps({"data": data}).encode())


def cfg(**kw):
    return JefitConfig(token="jfit_pat_test", backfill_start="2026-01-01", **kw)


def run(conn, fake, today, **kw):
    c = cfg(**kw)
    client = jefit.JefitClient(c, request=fake, sleep=lambda s: None)
    return jefit.sync(conn, c, client, today=today, log=lambda m: None)


def test_backfill_views_and_categories(conn, monkeypatch):
    monkeypatch.setattr(jefit, "EXERCISE_PAGE", 2)   # exercise paging over 4 exercises
    sessions = [
        session(1, "2026-03-02", [log(BENCH, wsets((185, 8), (185, 8), warmup=(95, 10)))], day_id="u_push"),
        session(2, "2026-03-03", [log(SQUAT, wsets((225, 5), (225, 5), (225, 5)))], day_id="u_legs"),
        # unplanned session: categorised from body parts (mostly back -> pull)
        session(3, "2026-03-04", [log(ROW, wsets((135, 10), (135, 10), (135, 10))), log(BENCH, wsets((135, 10)))]),
        # second session the same day: cardio
        session(4, "2026-03-04", [log(RUN, [{"index": 0, "type": "default", "duration": 1200, "distance": 2.0}], "cardio")], hour=18),
        session(5, "2026-03-05", [log(BENCH, wsets((100, 10)))], day_id="u_odd"),
    ]
    s = run(conn, FakeJefit(sessions), date(2026, 3, 10), categories={"arms & abs": "upper"})
    assert s["sessions"]["upserted"] == 5
    assert s["exercises"] == 6

    cats = dict(conn.execute("SELECT local_id, category || ':' || category_source FROM jefit_session"))
    assert cats == {1: "push:day_name", 2: "legs:day_name", 3: "pull:body_parts",
                    4: "cardio:body_parts", 5: "upper:config"}

    w = conn.execute("SELECT * FROM jefit_workout WHERE session_id = 1").fetchone()
    assert w["working_sets"] == 2 and w["volume_lb"] == 185 * 8 * 2   # warm-up excluded
    assert w["day_name"] == "Push (full gym)" and w["training_min"] == 50.0

    d = conn.execute("SELECT * FROM daily WHERE day = '2026-03-04'").fetchone()
    assert d["workouts"] == 2 and d["working_sets"] == 4
    assert d["volume_lb"] == 135 * 10 * 4
    assert set(d["workout_type"].split(",")) == {"pull", "cardio"}

    sets = conn.execute("SELECT exercise, set_type, weight_lb, weight_kg, reps FROM jefit_set WHERE session_id = 1").fetchall()
    assert [tuple(r) for r in sets][0] == ("Barbell Bench Press", "warm-up", 95, 43.09, 10)


def test_incremental_resync_and_prune(conn):
    sessions = [session(1, "2026-03-01", [log(BENCH, wsets((100, 5)))]),
                session(2, "2026-03-08", [log(BENCH, wsets((100, 5)))])]
    fake = FakeJefit(sessions)
    run(conn, fake, date(2026, 3, 9))
    # session 2 deleted in Jefit; a new one appears
    fake.sessions = [sessions[0], session(3, "2026-03-10", [log(BENCH, wsets((105, 5)))])]
    s = run(conn, fake, date(2026, 3, 10), overlap_days=3)
    assert s["sessions"] == {"from": "2026-03-06", "upserted": 1, "pruned": 1}
    assert {r[0] for r in conn.execute("SELECT local_id FROM jefit_session")} == {1, 3}
    # exercise catalogue isn't re-fetched when every exercise is already known
    assert s["exercises"] == 0


def test_dates_are_sent_as_unix_seconds(conn):
    fake = FakeJefit([])
    run(conn, fake, date(2026, 1, 5))
    q = next(q for p, q in fake.calls if p.endswith("/user/sessions"))
    assert q["startDate"].isdigit() and q["endDate"].isdigit()
    assert int(q["endDate"]) > int(q["startDate"])


def test_entitlement_error_is_explained(conn):
    def lapsed(method, url, headers=None, **_):
        return net.Response(403, {}, b'{"error":"entitlement_required","message":"Elite required"}')
    with pytest.raises(jefit.JefitApiError, match="Elite"):
        run(conn, lapsed, date(2026, 1, 5))
    assert conn.execute("SELECT status FROM ingest_run").fetchone()[0] == "error"


def test_missing_token():
    with pytest.raises(jefit.JefitApiError, match="No Jefit token"):
        jefit.JefitClient(JefitConfig(token=""))


def test_per_side_exercises_count_both_sides(conn):
    # Jefit flags one-arm lifts with double_entered_weight = "1": logged weight is one side.
    sessions = [session(1, "2026-03-02", [log(CURL, wsets((50, 10), (50, 10))), log(ROW, wsets((100, 10))),
                                          log(CABLE1, wsets((70, 12)), ), log(BENCH, wsets((135, 5), warmup=(95, 10)))])]
    run(conn, FakeJefit(sessions), date(2026, 3, 3))
    working = 50 * 10 * 2 * 2 + 100 * 10 + 70 * 12 * 2 + 135 * 5
    w = conn.execute("SELECT volume_lb, total_volume_lb FROM jefit_workout").fetchone()
    assert w["volume_lb"] == working
    assert w["total_volume_lb"] == working + 95 * 10      # Jefit's total_weight includes warm-ups
    assert conn.execute("SELECT DISTINCT sides FROM jefit_set WHERE exercise_id = ?", (CURL,)).fetchone()[0] == 2
