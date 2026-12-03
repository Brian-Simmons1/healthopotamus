"""Everything the dashboard shows, as one JSON document.

The page (web/index.html + app.js) fetches `api/dashboard.json` by relative URL, so the same
files work three ways: served live by `healthopotamus serve`, inside a Home Assistant ingress
panel, and as a static site written by `healthopotamus export-site` (e.g. the public demo).

Daily data is sent column-wise (one array per metric) to keep the payload small; the page
does date-range filtering and the recovery-driver statistics itself.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from healthopotamus import __version__

# daily view column -> short key in the payload
DAILY_FIELDS = {
    "sleep_score": "sleep_score",
    "readiness_score": "readiness",
    "total_sleep_s": "sleep_s",
    "avg_hrv_ms": "hrv",
    "resting_hr_bpm": "rhr",
    "temp_deviation_c": "temp",
    "steps": "steps",
    "workouts": "workouts",
    "workout_type": "workout_type",
    "working_sets": "sets",
    "volume_lb": "volume_lb",
    "training_min": "training_min",
    "nutrition_partial": "partial",
    "kcal": "kcal",
    "protein_g": "protein",
    "carbs_g": "carbs",
    "fat_g": "fat",
    "alcohol_g": "alcohol",
    "weight_lb": "weight_lb",
    "body_fat_pct": "body_fat",
    "lean_mass_lb": "lean_lb",
}

TOP_EXERCISES = 10


def build(conn: sqlite3.Connection) -> dict:
    dataset = conn.execute("SELECT value FROM app_setting WHERE key = 'dataset'").fetchone()
    cutoff = conn.execute("SELECT value FROM app_setting WHERE key = 'min_logged_kcal'").fetchone()

    cols = ", ".join(DAILY_FIELDS)
    rows = conn.execute(f"SELECT day, {cols} FROM daily ORDER BY day").fetchall()
    daily = {"day": [r[0] for r in rows]}
    for i, key in enumerate(DAILY_FIELDS.values(), start=1):
        daily[key] = [_round(r[i]) for r in rows]

    return {
        "meta": {
            "app": "Healthopotamus",
            "version": __version__,
            "dataset": dataset[0] if dataset else "personal",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "first_day": daily["day"][0] if rows else None,
            "last_day": daily["day"][-1] if rows else None,
            "units": {"weight": "lb"},
            "min_logged_kcal": float(cutoff[0]) if cutoff else None,
        },
        "daily": daily,
        "exercises": _exercises(conn),
        "runs": [list(r) for r in conn.execute(
            """SELECT day, ROUND(MAX(distance), 2) AS distance_mi, MAX(duration_s) AS duration_s
               FROM jefit_set WHERE record_type = 'cardio' AND distance > 0
               GROUP BY day ORDER BY day""")],
        "sources": _sources(conn),
    }


def _exercises(conn) -> list[dict]:
    """Most-trained weighted exercises, one point per training day: top set and estimated 1RM."""
    names = [r[0] for r in conn.execute(
        """SELECT exercise FROM jefit_set
           WHERE record_type = 'weight_and_reps' AND set_type IS NOT 'warm-up' AND exercise IS NOT NULL
           GROUP BY exercise ORDER BY COUNT(*) DESC LIMIT ?""", (TOP_EXERCISES,))]
    out = []
    for name in names:
        pts = conn.execute(
            """SELECT day, MAX(weight_lb) AS top_lb,
                      ROUND(MAX(CASE WHEN reps BETWEEN 1 AND 12 THEN weight_lb * (1 + reps / 30.0) END), 1) AS e1rm,
                      COUNT(*) AS sets, ROUND(SUM(volume_lb)) AS volume_lb, MAX(body_part) AS body_part
               FROM jefit_set
               WHERE exercise = ? AND record_type = 'weight_and_reps' AND set_type IS NOT 'warm-up'
               GROUP BY day ORDER BY day""", (name,)).fetchall()
        out.append({"name": name, "body_part": pts[-1][5] if pts else None,
                    "points": [[p[0], p[1], p[2], p[3], p[4]] for p in pts]})
    return out


def _sources(conn) -> list[dict]:
    def span(sql):
        r = conn.execute(sql).fetchone()
        return {"rows": r[0], "first": r[1], "last": r[2]}

    last_sync = {r[0]: {"at": r[1], "status": r[2]} for r in conn.execute(
        """SELECT source, finished_at, status FROM ingest_run
           WHERE id IN (SELECT MAX(id) FROM ingest_run GROUP BY source)""")}
    imports = {r[0]: r[1] for r in conn.execute("SELECT source, MAX(imported_at) FROM import_file GROUP BY source")}
    return [
        {"key": "oura", "name": "Oura Ring", "what": "Sleep, readiness, HRV, resting heart rate, activity",
         "kind": "sync", **span("SELECT COUNT(*), MIN(day), MAX(day) FROM oura_daily"),
         "last_update": last_sync.get("oura")},
        {"key": "jefit", "name": "Jefit", "what": "Strength workouts, sets, reps and weights",
         "kind": "sync", **span("SELECT COUNT(*), MIN(day), MAX(day) FROM jefit_session"),
         "last_update": last_sync.get("jefit")},
        {"key": "food", "name": "Food log", "what": "Calories and macros (Cronometer export)",
         "kind": "import", **span("SELECT COUNT(*), MIN(day), MAX(day) FROM nutrition_day"),
         "last_update": {"at": imports.get("cronometer"), "status": "ok"} if imports.get("cronometer") else None},
        {"key": "scale", "name": "Smart scale", "what": "Weight and body composition (scale app export)",
         "kind": "import", **span("SELECT COUNT(*), MIN(day), MAX(day) FROM scale_measurement"),
         "last_update": {"at": imports.get("scale"), "status": "ok"} if imports.get("scale") else None},
    ]


def _round(v):
    return round(v, 2) if isinstance(v, float) else v
