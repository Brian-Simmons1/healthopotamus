"""Healthopotamus MCP server: lets Claude (Claude Code, Claude Desktop) query your health database.

Read-only by construction: every call opens the database with SQLite's read-only mode and
`PRAGMA query_only`, so no tool can change data. Nothing here talks to Oura or Jefit.

Run:  healthopotamus-mcp          (stdio; normally started by the Claude app, not by hand)
Needs the optional dependency:  pip install -e ".[mcp]"
"""

from __future__ import annotations

import contextlib
from typing import Iterator

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from healthopotamus import __version__, db, query, settings

INSTRUCTIONS = """\
Healthopotamus holds one person's merged health data, one row per day in the `daily` view:
Oura (sleep, readiness, HRV, resting HR, activity), Jefit (strength workouts, sets, volume),
a food log (calories, macros) and a smart scale (weight, body composition).

Start with describe_data to see date ranges and metric names. Prefer the specific tools;
use run_sql for anything they don't cover (read-only SQLite; views: daily, jefit_workout,
jefit_set, nutrition_day, body_measurement, oura_sleep_period). Days with too little food
logged are marked nutrition_partial and their nutrition columns are blank on purpose.
When reporting relationships, give the number of days and remember correlation is not causation.
"""

server = MCPServer("healthopotamus", instructions=INSTRUCTIONS, version=__version__)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


@contextlib.contextmanager
def _conn() -> Iterator:
    path = settings.db_path()
    if not path.exists():
        raise ToolError(f"No database at {path}. Run `healthopotamus init` and `healthopotamus sync` first.")
    conn = db.connect(path, readonly=True)
    conn.execute("PRAGMA query_only = ON")
    try:
        yield conn
    except (query.QueryError, ValueError) as e:
        # A ToolError's message reaches Claude (other exceptions are reported as a bare crash),
        # so it can fix the call: unknown metric, bad date, rejected SQL, ...
        raise ToolError(str(e)) from e
    finally:
        conn.close()


@server.tool(annotations=READ_ONLY)
def describe_data() -> dict:
    """What data exists: sources with date ranges, last syncs, every daily metric with its unit, and the rules
    (partial food-log days, units). Call this first."""
    with _conn() as c:
        return query.describe_data(c)


@server.tool(annotations=READ_ONLY)
def daily_summary(start: str | None = None, end: str | None = None, metrics: list[str] | None = None) -> dict:
    """Day-by-day rows from the merged `daily` view. Dates are YYYY-MM-DD (default: the last 14 days).
    `metrics` limits the columns (e.g. ["sleep_score", "kcal", "volume_lb"]); default is every column.
    Max 120 days per call; use trend for longer periods."""
    with _conn() as c:
        return query.daily_summary(c, start, end, metrics)


@server.tool(annotations=READ_ONLY)
def trend(metric: str, start: str | None = None, end: str | None = None, bucket: str = "month") -> dict:
    """Average / min / max of one daily metric per day, week, month or year (default: monthly over the last year).
    Example: trend("avg_hrv_ms", "2025-01-01", bucket="month")."""
    with _conn() as c:
        return query.trend(c, metric, start, end, bucket)


@server.tool(annotations=READ_ONLY)
def compare(metric_a: str, metric_b: str, lag_days: int = 0,
            start: str | None = None, end: str | None = None) -> dict:
    """How metric_b relates to metric_a, `lag_days` later (e.g. protein_g vs next-day readiness_score: lag_days=1).
    Returns Pearson and Spearman correlation, the number of days, and the average of B in each third of A."""
    with _conn() as c:
        return query.compare(c, metric_a, metric_b, lag_days, start, end)


@server.tool(annotations=READ_ONLY)
def workouts(start: str | None = None, end: str | None = None, category: str | None = None) -> dict:
    """Jefit workouts in a date range (default: last 14 days) with category (push/pull/legs/upper/lower/full_body/
    mixed/cardio), routine day, duration, working sets, volume (lb) and the exercises done."""
    with _conn() as c:
        return query.workouts(c, start, end, category)


@server.tool(annotations=READ_ONLY)
def exercise_progress(exercise: str, start: str | None = None, end: str | None = None,
                      bucket: str = "month") -> dict:
    """Progress on an exercise over time: top weight, estimated 1-rep max, working sets and volume per period.
    `exercise` matches by name substring, e.g. "squat" or "bench press"."""
    with _conn() as c:
        return query.exercise_progress(c, exercise, start, end, bucket)


@server.tool(annotations=READ_ONLY)
def run_sql(sql: str, limit: int = 200) -> dict:
    """Run one read-only SQLite query (SELECT/WITH) for anything the other tools don't cover. Max 1000 rows, 5 s.
    Useful views: daily, jefit_workout, jefit_set, nutrition_day, body_measurement, oura_sleep_period."""
    with _conn() as c:
        return query.run_sql(c, sql, limit)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
