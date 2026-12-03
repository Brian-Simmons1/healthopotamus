"""Read-only questions over the database. Used by the MCP server; plain functions so they can
be tested (and reused) without MCP.

Every function takes an open connection and returns plain JSON-able data. Metric and column
names are checked against the real `daily` columns, never interpolated from user input.
"""

from __future__ import annotations

import math
import sqlite3
import time
from datetime import date, timedelta

MAX_ROWS = 200
QUERY_TIMEOUT_S = 5.0

# Plain-language notes for the metrics people ask about most. Others are self-explanatory.
METRIC_NOTES = {
    "sleep_score": "Oura sleep score, 0-100",
    "readiness_score": "Oura readiness score, 0-100",
    "activity_score": "Oura activity score, 0-100",
    "total_sleep_s": "main sleep duration, seconds",
    "deep_sleep_s": "deep sleep, seconds",
    "rem_sleep_s": "REM sleep, seconds",
    "avg_hrv_ms": "average HRV during the main sleep, ms",
    "resting_hr_bpm": "lowest heart rate during the main sleep, bpm",
    "temp_deviation_c": "skin temperature deviation from baseline, deg C",
    "workouts": "number of Jefit workouts that day",
    "workout_type": "push / pull / legs / upper / lower / full_body / mixed / cardio",
    "working_sets": "sets excluding warm-ups",
    "volume_lb": "sum of weight x reps over working sets, lb (per-side exercises count both sides)",
    "training_min": "workout + rest time, minutes",
    "nutrition_partial": "1 if that day's food log is below the min_logged_kcal cutoff (nutrition columns then blank)",
    "kcal": "calories eaten (blank on partly logged days)",
    "protein_g": "protein eaten, g (blank on partly logged days)",
    "weight_lb": "first weigh-in of the day, lb",
    "body_fat_pct": "scale body fat estimate, % (bioimpedance: trend, not exact)",
    "lean_mass_lb": "scale lean mass estimate, lb",
}

BUCKETS = {
    "day": "day",
    "week": "strftime('%Y-W%W', day)",
    "month": "substr(day, 1, 7)",
    "year": "substr(day, 1, 4)",
}


class QueryError(ValueError):
    pass


# --- helpers ---------------------------------------------------------------------------

def daily_columns(conn: sqlite3.Connection) -> list[str]:
    return [r[1] for r in conn.execute("PRAGMA table_info(daily)")]


def numeric_metrics(conn: sqlite3.Connection) -> list[str]:
    text = {"day", "bedtime_start", "bedtime_end", "workout_type", "nutrition_source"}
    return [c for c in daily_columns(conn) if c not in text]


def _metric(conn, name: str) -> str:
    if name not in numeric_metrics(conn):
        raise QueryError(f"Unknown metric {name!r}. Call describe_data for the list of metrics.")
    return name


def _range(start: str | None, end: str | None, default_days: int) -> tuple[str, str]:
    end_d = date.fromisoformat(end) if end else date.today()
    start_d = date.fromisoformat(start) if start else end_d - timedelta(days=default_days - 1)
    if start_d > end_d:
        raise QueryError("start is after end")
    return start_d.isoformat(), end_d.isoformat()


def _rows(cur: sqlite3.Cursor, limit: int = MAX_ROWS) -> dict:
    cols = [c[0] for c in cur.description]
    rows = cur.fetchmany(limit + 1)
    out = {"columns": cols, "rows": [list(r) for r in rows[:limit]]}
    if len(rows) > limit:
        out["truncated"] = f"more than {limit} rows; narrow the date range or aggregate"
    return out


# --- tools -----------------------------------------------------------------------------

def describe_data(conn: sqlite3.Connection) -> dict:
    def span(sql):
        r = conn.execute(sql).fetchone()
        return {"rows": r[0], "first": r[1], "last": r[2]}

    cutoff = conn.execute("SELECT value FROM app_setting WHERE key = 'min_logged_kcal'").fetchone()
    return {
        "sources": {
            "oura (sleep, readiness, HRV, activity)": span("SELECT COUNT(*), MIN(day), MAX(day) FROM oura_daily"),
            "jefit (workouts)": span("SELECT COUNT(*), MIN(day), MAX(day) FROM jefit_session"),
            "nutrition (food log)": span("SELECT COUNT(*), MIN(day), MAX(day) FROM nutrition_day"),
            "scale (weight, body composition)": span("SELECT COUNT(*), MIN(day), MAX(day) FROM scale_measurement"),
        },
        "last_syncs": [dict(source=r[0], finished_at=r[1], status=r[2]) for r in conn.execute(
            "SELECT source, MAX(finished_at), status FROM ingest_run GROUP BY source")],
        "daily_metrics": {c: METRIC_NOTES.get(c, "") for c in daily_columns(conn) if c != "day"},
        "rules": [
            f"Days with fewer than {cutoff[0] if cutoff else '?'} kcal logged count as partly logged: "
            "their nutrition columns in `daily` are blank and nutrition_partial = 1.",
            "Weights are lb as logged; *_kg columns are conversions.",
            "One row per calendar day (local time). A sleep belongs to the day you woke up.",
            "Scale body-composition numbers are estimates; use them for trends.",
        ],
        "other_views": ["jefit_workout (one row per workout)", "jefit_set (one row per set)",
                        "nutrition_day (raw, unfiltered)", "body_measurement (every weigh-in)",
                        "oura_sleep_period (every sleep incl. naps)"],
    }


def daily_summary(conn, start: str | None = None, end: str | None = None,
                  metrics: list[str] | None = None) -> dict:
    start, end = _range(start, end, 14)
    cols = ["day"] + ([_metric(conn, m) if m != "workout_type" else m for m in metrics]
                      if metrics else daily_columns(conn)[1:])
    cur = conn.execute(f"SELECT {', '.join(cols)} FROM daily WHERE day BETWEEN ? AND ? ORDER BY day",
                       (start, end))
    return {"start": start, "end": end, **_rows(cur, 120)}


def trend(conn, metric: str, start: str | None = None, end: str | None = None,
          bucket: str = "month") -> dict:
    m = _metric(conn, metric)
    if bucket not in BUCKETS:
        raise QueryError(f"bucket must be one of {', '.join(BUCKETS)}")
    start, end = _range(start, end, 365)
    cur = conn.execute(
        f"""SELECT {BUCKETS[bucket]} AS period, COUNT({m}) AS days_with_data,
                   ROUND(AVG({m}), 2) AS avg, MIN({m}) AS min, MAX({m}) AS max
            FROM daily WHERE day BETWEEN ? AND ? GROUP BY period HAVING COUNT({m}) > 0 ORDER BY period""",
        (start, end))
    return {"metric": m, "bucket": bucket, "start": start, "end": end, **_rows(cur)}


def compare(conn, metric_a: str, metric_b: str, lag_days: int = 0,
            start: str | None = None, end: str | None = None) -> dict:
    """How metric_b on day d+lag relates to metric_a on day d."""
    a, b = _metric(conn, metric_a), _metric(conn, metric_b)
    if not -30 <= lag_days <= 30:
        raise QueryError("lag_days must be between -30 and 30")
    start, end = _range(start, end, 3650)
    pairs = [(x, y) for x, y in conn.execute(
        f"""SELECT d1.{a}, d2.{b} FROM daily d1 JOIN daily d2 ON d2.day = date(d1.day, ?)
            WHERE d1.day BETWEEN ? AND ? AND d1.{a} IS NOT NULL AND d2.{b} IS NOT NULL""",
        (f"{lag_days:+d} days", start, end))]
    n = len(pairs)
    out = {"metric_a": a, "metric_b": b, "lag_days": lag_days, "start": start, "end": end, "n_days": n}
    if n < 10:
        out["note"] = "fewer than 10 days with both metrics; not enough to say anything"
        return out
    r, rho = _pearson(pairs), _pearson(_ranks(pairs))
    out["pearson_r"] = None if math.isnan(r) else round(r, 3)          # None: a metric never varied
    out["spearman_rho"] = None if math.isnan(rho) else round(rho, 3)
    # Plain-language view: average of B in each third of A.
    srt = sorted(pairs)
    thirds = [srt[: n // 3], srt[n // 3: 2 * n // 3], srt[2 * n // 3:]]
    out["by_thirds_of_a"] = [
        {"a_range": [t[0][0], t[-1][0]], "days": len(t), "avg_b": round(sum(y for _, y in t) / len(t), 2)}
        for t in thirds if t]
    out["caveat"] = "Correlation over observational data; other factors (illness, travel, cuts) can drive both."
    return out


def workouts(conn, start: str | None = None, end: str | None = None, category: str | None = None) -> dict:
    start, end = _range(start, end, 14)
    sql = """SELECT day, substr(started_at, 12, 5) AS time, category, day_name, training_min,
                    working_sets, volume_lb, records_broken,
                    (SELECT GROUP_CONCAT(name, '; ') FROM (
                        SELECT DISTINCT exercise AS name FROM jefit_set x
                        WHERE x.session_id = w.session_id)) AS exercises
             FROM jefit_workout w WHERE day BETWEEN ? AND ?"""
    args: list = [start, end]
    if category:
        sql += " AND category = ?"
        args.append(category)
    return {"start": start, "end": end, **_rows(conn.execute(sql + " ORDER BY started_at", args), 100)}


def exercise_progress(conn, exercise: str, start: str | None = None, end: str | None = None,
                      bucket: str = "month") -> dict:
    if bucket not in BUCKETS:
        raise QueryError(f"bucket must be one of {', '.join(BUCKETS)}")
    start, end = _range(start, end, 3650)
    names = [r[0] for r in conn.execute(
        """SELECT exercise, COUNT(*) n FROM jefit_set
           WHERE exercise LIKE ? AND record_type = 'weight_and_reps' AND day BETWEEN ? AND ?
           GROUP BY exercise ORDER BY n DESC""", (f"%{exercise}%", start, end))]
    if not names:
        raise QueryError(f"No weighted exercise matching {exercise!r} in that range.")
    results = []
    for name in names[:5]:
        cur = conn.execute(
            f"""SELECT {BUCKETS[bucket]} AS period, COUNT(*) AS working_sets,
                       MAX(weight_lb) AS top_weight_lb,
                       ROUND(MAX(CASE WHEN reps BETWEEN 1 AND 12 THEN weight_lb * (1 + reps / 30.0) END), 1)
                           AS est_1rm_lb,
                       ROUND(SUM(volume_lb)) AS volume_lb
                FROM jefit_set
                WHERE exercise = ? AND record_type = 'weight_and_reps' AND set_type IS NOT 'warm-up'
                  AND day BETWEEN ? AND ?
                GROUP BY period ORDER BY period""", (name, start, end))
        results.append({"exercise": name, **_rows(cur)})
    out = {"bucket": bucket, "start": start, "end": end, "results": results,
           "note": "est_1rm_lb uses the Epley formula on sets of 1-12 reps."}
    if len(names) > 5:
        out["other_matches"] = names[5:20]
    return out


def run_sql(conn, sql: str, limit: int = MAX_ROWS) -> dict:
    """One read-only statement, with a row cap and a time limit."""
    limit = max(1, min(int(limit), 1000))
    deadline = time.monotonic() + QUERY_TIMEOUT_S
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(sql)
        if cur.description is None:
            raise QueryError("Only queries that return rows (SELECT / WITH / PRAGMA) are allowed.")
        return _rows(cur, limit)
    except sqlite3.OperationalError as e:
        if "interrupted" in str(e):
            raise QueryError(f"Query took longer than {QUERY_TIMEOUT_S:.0f}s; add filters or aggregate.") from e
        raise QueryError(str(e)) from e
    except (sqlite3.Error, sqlite3.Warning) as e:
        raise QueryError(str(e)) from e
    finally:
        conn.set_progress_handler(None, 0)


# --- stats -----------------------------------------------------------------------------

def _pearson(pairs) -> float:
    n = len(pairs)
    mx = sum(x for x, _ in pairs) / n
    my = sum(y for _, y in pairs) / n
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    return sxy / math.sqrt(sxx * syy) if sxx and syy else float("nan")


def _ranks(pairs):
    def rank(vals):
        order = sorted(range(len(vals)), key=vals.__getitem__)
        r = [0.0] * len(vals)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r
    xs, ys = rank([x for x, _ in pairs]), rank([y for _, y in pairs])
    return list(zip(xs, ys))
