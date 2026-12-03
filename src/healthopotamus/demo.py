"""Synthetic demo data: a believable fake person, written through the same raw tables real
sources use, so every view, the dashboard and the MCP server work on it unchanged.

The story (deterministic for a given seed):
  * a push/pull/legs lifter training most days, with progressive overload and a deload
    every 8th week;
  * a weight cut in phases (cut, maintenance, cut, maintenance), ~205 -> ~165 lb;
  * sleep and HRV that respond to training, alcohol, protein and sleep the night before;
  * one illness week (HRV down, resting HR and temperature up) and one vacation week;
  * a food log that starts patchy, gets consistent, and has some partly logged days;
  * treadmill runs that ramp up over the last six months (half-marathon training);
  * smart-scale weigh-ins on most mornings, with day-to-day water noise.

Nothing here is real. Every number is generated.
"""

from __future__ import annotations

import json
import math
import random
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from healthopotamus import db

DEMO_MARKER = "demo"


class DemoRefused(RuntimeError):
    pass


# --- exercise catalogue -------------------------------------------------------------------

@dataclass(frozen=True)
class Ex:
    id: str
    name: str
    body_part: str
    base_lb: float          # starting working weight
    step: float             # plate increment
    reps: tuple[int, int]
    sets: int
    per_side: bool = False
    compound: bool = False


PUSH = [
    Ex("d_100000000001", "Barbell Bench Press", "chest", 155, 5, (6, 9), 4, compound=True),
    Ex("d_100000000002", "Dumbbell Incline Bench Press", "chest", 55, 5, (8, 11), 3, per_side=True),
    Ex("d_100000000003", "Dumbbell Seated Shoulder Press", "shoulders", 45, 5, (8, 11), 3, per_side=True),
    Ex("d_100000000004", "Cable Lateral Raise", "shoulders", 15, 2.5, (12, 15), 3, per_side=True),
    Ex("d_100000000005", "Cable Triceps Pushdown", "triceps", 55, 5, (10, 13), 3),
]
PULL = [
    Ex("d_100000000011", "Barbell Bent-Over Row", "back", 135, 5, (6, 9), 4, compound=True),
    Ex("d_100000000012", "Cable Lat Pulldown", "back", 130, 5, (8, 11), 3),
    Ex("d_100000000013", "Dumbbell One-Arm Row", "back", 60, 5, (8, 11), 3, per_side=True),
    Ex("d_100000000014", "EZ Bar Curl", "biceps", 65, 5, (8, 12), 3),
    Ex("d_100000000015", "Cable Face Pull", "shoulders", 45, 5, (12, 15), 3),
]
LEGS = [
    Ex("d_100000000021", "Barbell Squat", "upper_legs", 185, 5, (5, 8), 4, compound=True),
    Ex("d_100000000022", "Barbell Romanian Deadlift", "upper_legs", 155, 5, (8, 10), 3),
    Ex("d_100000000023", "Machine Leg Press", "upper_legs", 270, 10, (10, 12), 3),
    Ex("d_100000000024", "Machine Seated Leg Curl", "upper_legs", 90, 5, (10, 13), 3),
    Ex("d_100000000025", "Machine Standing Calf Raise", "lower_legs", 150, 10, (12, 15), 3),
]
TREADMILL = Ex("d_100000000031", "Treadmill Running", "cardio", 0, 0, (0, 0), 1)
ROUTINE = [("u_demo_push", "Push", PUSH), ("u_demo_pull", "Pull", PULL), ("u_demo_legs", "Legs", LEGS)]


# --- the person ---------------------------------------------------------------------------

def _deficit(i: int) -> float:
    """Planned daily calorie deficit by day index: cut, maintain, cut, maintain."""
    if i < 180:
        return 450
    if i < 300:
        return 0
    if i < 480:
        return 400
    return 50


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def generate(conn: sqlite3.Connection, *, end: date | None = None, days: int = 730, seed: int = 42) -> dict:
    """Fill an EMPTY (or previous demo) database with synthetic data. Returns counts."""
    _guard(conn)
    rng = random.Random(seed)
    end = end or date.today()
    start = end - timedelta(days=days - 1)
    now = db.now_utc()

    _wipe(conn)
    conn.execute("INSERT INTO app_setting (key, value) VALUES ('dataset', ?) "
                 "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (DEMO_MARKER,))
    for sha, source, kind in [("demo-cronometer", "cronometer", "daily_summary"),
                              ("demo-scale", "scale", "body_composition")]:
        conn.execute("INSERT INTO import_file VALUES (?, ?, ?, 'demo', 'demo', 0, NULL, NULL, ?)",
                     (sha, source, kind, now))

    # Exercise catalogue and routine days.
    for ex in PUSH + PULL + LEGS + [TREADMILL]:
        conn.execute(
            "INSERT INTO jefit_exercise (id, local_id, name, body_parts, input_format, double_entered_weight,"
            " unilateral, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ex.id, ex.id, ex.name, json.dumps([ex.body_part]),
             "cardio" if ex is TREADMILL else "weight_and_reps", int(ex.per_side), int(ex.per_side), now))
    for day_id, name, _ in ROUTINE:
        conn.execute("INSERT INTO jefit_day VALUES (?, ?, 'u_demo_ppl', 'PPL', ?)", (day_id, name, now))

    illness = set(range(days - 260, days - 253))              # a week sick
    vacation = set(range(days - 400, days - 391))             # nine days away
    running_from = days - 180                                 # half-marathon block

    weight = 205.0
    lean0 = 146.0
    best_e1rm: dict[str, float] = {}
    rotation = 0
    session_id = 1_700_000_000
    prev = {"alcohol": 0.0, "legs": False, "protein": 150.0, "sleep_h": 7.0, "trained": False}
    counts = {"days": days, "workouts": 0, "food_days": 0, "weigh_ins": 0}

    for i in range(days):
        d = start + timedelta(days=i)
        ds = d.isoformat()
        weekend = d.weekday() >= 5
        sick = i in illness
        away = i in vacation
        fitness = 1 - math.exp(-i / 300)                       # 0 -> ~0.9 over two years

        # --- last night's sleep and this morning's recovery (Oura) ---------------------
        sleep_h = (7.15 + (-0.35 if weekend else 0) - 0.4 * (prev["alcohol"] > 0) - (0.6 if away else 0)
                   - (0.5 if sick else 0) + rng.gauss(0, 0.45))
        sleep_h = _clamp(sleep_h, 4.2, 9.3)
        hrv_base = 31 + 13 * fitness
        hrv = (hrv_base + 3.0 * (sleep_h - 7) - 0.12 * prev["alcohol"] - (2.5 if prev["legs"] else 0)
               + 0.09 * (prev["protein"] - 150) - (11 if sick else 0) - (3 if away else 0) + rng.gauss(0, 3.5))
        hrv = round(_clamp(hrv, 12, 80))
        rhr_base = 66 - 8 * fitness
        rhr = round(rhr_base + 0.06 * prev["alcohol"] + (6 if sick else 0) + rng.gauss(0, 1.4))
        temp = round((0.55 if sick else 0) + 0.004 * prev["alcohol"] + rng.gauss(0, 0.13), 2)
        efficiency = round(_clamp(88 + rng.gauss(0, 3) - (4 if prev["alcohol"] else 0), 70, 98))
        total_s = int(sleep_h * 3600)
        deep_s = int(total_s * _clamp(rng.gauss(0.18, 0.03), 0.08, 0.28))
        rem_s = int(total_s * _clamp(rng.gauss(0.22, 0.03), 0.12, 0.32))
        bed = datetime.combine(d - timedelta(days=1), datetime.min.time()) + timedelta(
            hours=22.75 + (0.8 if weekend else 0) + rng.gauss(0, 0.4))
        wake = bed + timedelta(seconds=total_s / (efficiency / 100))
        sleep_score = round(_clamp(52 + 7 * (sleep_h - 5.5) + 0.35 * (efficiency - 80) + rng.gauss(0, 3), 35, 98))
        readiness = round(_clamp(74 + 0.8 * (hrv - hrv_base) + 2.5 * (sleep_h - 7) - 1.6 * (rhr - rhr_base)
                                 - (9 if sick else 0) + rng.gauss(0, 3), 30, 99))

        # --- today's training (Jefit) -------------------------------------------------
        trains = not (sick or away) and rng.random() > 0.07
        legs_today = False
        if trains:
            day_id, day_name, exercises = ROUTINE[rotation % 3]
            rotation += 1
            legs_today = day_name == "Legs"
            deload = (i // 7) % 8 == 7
            cut_drag = 0.15 if _deficit(i) > 300 else 0.0
            progress = 1 + (0.32 - cut_drag * 0.5) * fitness
            started = datetime.combine(d, datetime.min.time()) + timedelta(hours=8.3 + rng.gauss(0, 0.8))
            logs, records = [], 0
            for n, ex in enumerate(exercises):
                w = ex.base_lb * progress * (0.85 if deload else 1)
                w = max(ex.step, round(w / ex.step) * ex.step)
                sets = []
                if ex.compound and rng.random() < 0.45:
                    sets.append({"index": 0, "type": "warm-up", "weight": round(w * 0.5 / ex.step) * ex.step,
                                 "reps": 10})
                for s in range(ex.sets):
                    reps = rng.randint(*ex.reps) - (1 if s == ex.sets - 1 and rng.random() < 0.5 else 0)
                    sets.append({"index": len(sets), "type": "default", "weight": w, "reps": max(1, reps),
                                 "interval": 90 if ex.compound else 60})
                e1rm = max(s["weight"] * (1 + s["reps"] / 30) for s in sets if s["type"] == "default")
                if e1rm > best_e1rm.get(ex.id, 0) + 0.5:
                    if ex.id in best_e1rm:
                        records += 1
                    best_e1rm[ex.id] = e1rm
                logs.append({"local_id": session_id * 10 + n, "exercise_id": ex.id, "record_type": "weight_and_reps",
                             "log_sets": sets})
            if i >= running_from and rng.random() < 0.45:
                weeks_in = (i - running_from) / 7
                km = round(_clamp(3 + weeks_in * 0.45 + rng.gauss(0, 0.8), 2, 16), 1)
                pace_s = _clamp(400 - weeks_in * 2.2 + rng.gauss(0, 12), 300, 430)
                logs.append({"local_id": session_id * 10 + 9, "exercise_id": TREADMILL.id, "record_type": "cardio",
                             "log_sets": [{"index": 0, "type": "default", "duration": int(km * pace_s),
                                           "distance": round(km * 0.621371, 2), "calories": int(km * 70)}]})
            workout_s = sum(len(l["log_sets"]) for l in logs) * 55 + rng.randint(0, 300)
            rest_s = sum(len(l["log_sets"]) for l in logs) * 70
            session = {"id": session_id * 3, "local_id": session_id, "date": int(started.timestamp()),
                       "day_id": day_id, "total_time": workout_s + rest_s + rng.randint(120, 900),
                       "workout_time": workout_s, "rest_time": rest_s, "exercise_count": len(logs),
                       "records_broken": records, "mode": "traditional", "logs": logs}
            conn.execute("INSERT INTO jefit_session (local_id, day, started_at, day_id, data, fetched_at)"
                         " VALUES (?, ?, ?, ?, ?, ?)",
                         (session_id, ds, started.isoformat(timespec="seconds"), day_id, json.dumps(session), now))
            session_id += 1
            counts["workouts"] += 1

        # --- activity (Oura) ------------------------------------------------------------
        steps = int(_clamp(rng.gauss(8200, 2200) + (4000 if away else 0) - (3500 if sick else 0), 1500, 24000))
        active_kcal = int(steps * 0.045 + (260 if trains else 0))

        # --- food (Cronometer-style log) -----------------------------------------------
        tdee = 14.8 * weight + active_kcal + 200
        alcohol = 0.0
        if d.weekday() in (4, 5) and not sick and rng.random() < 0.3:
            alcohol = round(rng.uniform(18, 60), 1)
        if away:
            alcohol = round(rng.uniform(10, 45), 1) if rng.random() < 0.6 else 0.0
        intake = tdee - _deficit(i) + (300 if weekend else 0) + (350 if away else 0) + rng.gauss(0, 220)
        protein = _clamp(rng.gauss(0.95 * weight * (0.85 + 0.2 * fitness), 22), 70, 240)
        logged = not away and rng.random() < (0.5 if i < 150 else 0.86)
        if logged:
            partial = rng.random() < 0.06
            kcal = rng.uniform(350, 950) if partial else intake
            p = protein * (kcal / intake)
            fat = kcal * _clamp(rng.gauss(0.3, 0.04), 0.2, 0.42) / 9
            carbs = max(0, (kcal - p * 4 - fat * 9 - alcohol * 7) / 4)
            row = {"Energy (kcal)": round(kcal, 1), "Protein (g)": round(p, 1), "Carbs (g)": round(carbs, 1),
                   "Fat (g)": round(fat, 1), "Fiber (g)": round(_clamp(rng.gauss(28, 7), 5, 60), 1),
                   "Sugars (g)": round(carbs * rng.uniform(0.2, 0.35), 1),
                   "Sodium (mg)": round(rng.gauss(2600, 500)), "Caffeine (mg)": rng.choice([0, 95, 190, 200, 285]),
                   "Alcohol (g)": alcohol, "Completed": not partial and rng.random() < 0.4}
            conn.execute("INSERT INTO cronometer_daily VALUES (?, ?, 'demo-cronometer', ?)", (ds, json.dumps(row), now))
            counts["food_days"] += 1

        # --- body (scale) -----------------------------------------------------------------
        weight += (intake - tdee) / 3500
        lean = lean0 - 0.2 * (205 - weight) + 3 * fitness
        if not away and rng.random() < 0.72:
            shown = round(weight + rng.gauss(0, 0.9) + 0.02 * prev["alcohol"], 1)
            bf = _clamp((shown - lean) / shown * 100 + rng.gauss(0, 0.7), 8, 40)
            lean_shown = shown * (1 - bf / 100)
            at = datetime.combine(d, datetime.min.time()) + timedelta(hours=6.6 + rng.gauss(0, 0.5))
            scale = {"Weight": shown, "BMI": round(shown * 703 / 70 ** 2, 1), "Body Fat(%)": round(bf, 1),
                     "Lean Body Mass": round(lean_shown, 1), "Muscle Mass": round(lean_shown * 0.95, 1),
                     "Skeletal Muscle Rate": round(_clamp(36 + (30 - bf) * 0.55, 30, 55), 1),
                     "Subcutaneous Fat": round(bf * 0.66, 1), "VisceralFat": round(_clamp(bf / 2.4, 3, 16)),
                     "Body Water(%)": round(_clamp(66 - bf * 0.55, 45, 65), 1),
                     "Protein Rate": round(_clamp(20 - bf * 0.18, 10, 20), 1), "Bone Mass": 6.6,
                     "BMR": round(370 + 21.6 * lean_shown * 0.4536), "Body Type": "Standard",
                     "body Score": round(_clamp(100 - bf, 60, 98)), "Note": ""}
            conn.execute("INSERT INTO scale_measurement VALUES (?, ?, 'lb', ?, 'demo-scale', ?)",
                         (at.isoformat(timespec="seconds"), ds, json.dumps(scale), now))
            counts["weigh_ins"] += 1

        # --- Oura documents ----------------------------------------------------------------
        docs = {
            "daily_sleep": {"score": sleep_score, "contributors": {
                "deep_sleep": round(_clamp(deep_s / 54, 30, 100)), "efficiency": efficiency,
                "rem_sleep": round(_clamp(rem_s / 72, 30, 100)), "total_sleep": round(_clamp(sleep_h * 12, 30, 100))}},
            "sleep": {"type": "long_sleep", "bedtime_start": bed.isoformat(timespec="seconds"),
                      "bedtime_end": wake.isoformat(timespec="seconds"), "time_in_bed": int((wake - bed).total_seconds()),
                      "total_sleep_duration": total_s, "deep_sleep_duration": deep_s, "rem_sleep_duration": rem_s,
                      "light_sleep_duration": total_s - deep_s - rem_s, "efficiency": efficiency,
                      "average_hrv": hrv, "lowest_heart_rate": rhr, "average_heart_rate": rhr + 6,
                      "latency": int(_clamp(rng.gauss(700, 300), 60, 2400))},
            "daily_readiness": {"score": readiness, "temperature_deviation": temp,
                                "contributors": {"hrv_balance": round(_clamp(50 + (hrv - hrv_base) * 3, 1, 100))}},
            "daily_activity": {"score": round(_clamp(60 + steps / 400 + rng.gauss(0, 5), 30, 100)), "steps": steps,
                               "active_calories": active_kcal, "total_calories": int(tdee)},
            "daily_stress": {"stress_high": int(_clamp(rng.gauss(5400, 2400) + (3600 if sick else 0), 0, 30000)),
                             "recovery_high": int(_clamp(rng.gauss(4200, 1800), 0, 20000)),
                             "day_summary": "restored" if readiness > 80 else "normal" if readiness > 60 else "stressful"},
            "daily_spo2": {"spo2_percentage": {"average": round(_clamp(rng.gauss(97, 0.6), 93, 100), 1)}},
        }
        for endpoint, doc in docs.items():
            doc = {"id": f"{endpoint}-{ds}", "day": ds, **doc}
            conn.execute("INSERT INTO oura_document VALUES (?, ?, ?, ?, ?)",
                         (endpoint, doc["id"], ds, json.dumps(doc), now))

        prev = {"alcohol": alcohol, "legs": legs_today, "protein": protein, "sleep_h": sleep_h, "trained": trains}

    # Bookkeeping so status / describe_data look like a healthy install.
    for source in ("oura", "jefit"):
        conn.execute("INSERT INTO ingest_run (source, started_at, finished_at, status, detail)"
                     " VALUES (?, ?, ?, 'ok', '{\"demo\": true}')", (source, now, now))
    for sha, table in (("demo-cronometer", "cronometer_daily"), ("demo-scale", "scale_measurement")):
        n, lo, hi = conn.execute(f"SELECT COUNT(*), MIN(day), MAX(day) FROM {table}").fetchone()
        conn.execute("UPDATE import_file SET rows = ?, first_day = ?, last_day = ? WHERE sha256 = ?", (n, lo, hi, sha))
    conn.commit()

    from healthopotamus.settings import JefitConfig
    from healthopotamus.sources.jefit import recategorize
    recategorize(conn, JefitConfig())
    return counts


def is_demo(conn: sqlite3.Connection) -> bool:
    r = conn.execute("SELECT value FROM app_setting WHERE key = 'dataset'").fetchone()
    return bool(r and r[0] == DEMO_MARKER)


def _guard(conn: sqlite3.Connection) -> None:
    """Never overwrite real data: only an empty or demo database may be (re)filled."""
    if is_demo(conn):
        return
    has_data = any(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in
                   ("oura_document", "jefit_session", "cronometer_daily", "scale_measurement"))
    if has_data:
        raise DemoRefused("This database has real data. Point --data-dir at a separate folder for the demo.")


def _wipe(conn: sqlite3.Connection) -> None:
    for t in ("oura_document", "jefit_session", "jefit_exercise", "jefit_day", "cronometer_daily",
              "scale_measurement", "import_file", "ingest_run", "sync_state"):
        conn.execute(f"DELETE FROM {t}")
