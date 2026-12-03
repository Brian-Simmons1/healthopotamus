"""Query tools + MCP server, against synthetic data."""

import asyncio
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from healthopotamus import db, query, settings
from healthopotamus.sources import files

FIX = Path(__file__).parent / "fixtures"


def seed(conn, days=40):
    """Synthetic Oura sleep + nutrition with a built-in relationship: more protein -> higher next-day readiness."""
    start = date(2026, 1, 1)
    for i in range(days):
        d = (start + timedelta(days=i)).isoformat()
        protein = 100 + (i % 5) * 20
        conn.execute("INSERT INTO oura_document VALUES ('daily_readiness', ?, ?, ?, 'now')",
                     (f"r{i}", d, json.dumps({"day": d, "score": 60 + (i % 5) * 5 if i else 60})))
        kcal = 600 if i == 10 else 2000          # one partly logged day
        conn.execute("INSERT INTO import_file VALUES ('sha', 'cronometer', 'daily_summary', 'x', 'x', 0, NULL, NULL, 'now') "
                     "ON CONFLICT DO NOTHING")
        conn.execute("INSERT INTO cronometer_daily VALUES (?, ?, 'sha', 'now')",
                     (d, json.dumps({"Energy (kcal)": kcal, "Protein (g)": protein})))
    conn.commit()


def test_partial_food_days_are_blanked_in_daily(conn):
    seed(conn)
    r = conn.execute("SELECT kcal, protein_g, nutrition_partial FROM daily WHERE day = '2026-01-11'").fetchone()
    assert tuple(r) == (None, None, 1)
    assert conn.execute("SELECT kcal FROM nutrition_day WHERE day = '2026-01-11'").fetchone()[0] == 600  # raw kept
    # cutoff comes from config
    settings.apply_db_settings(conn, settings.Config(oura=settings.OuraConfig(),
                                                     nutrition=settings.NutritionConfig(min_logged_kcal=500)))
    assert conn.execute("SELECT kcal FROM daily WHERE day = '2026-01-11'").fetchone()[0] == 600


def test_describe_and_summary(conn):
    seed(conn)
    d = query.describe_data(conn)
    assert d["sources"]["oura (sleep, readiness, HRV, activity)"]["first"] == "2026-01-01"
    assert "kcal" in d["daily_metrics"] and "1000" in d["rules"][0]
    s = query.daily_summary(conn, "2026-01-01", "2026-01-03", ["readiness_score", "protein_g"])
    assert s["columns"] == ["day", "readiness_score", "protein_g"] and len(s["rows"]) == 3


def test_trend_and_compare(conn):
    seed(conn)
    t = query.trend(conn, "protein_g", "2026-01-01", "2026-02-28", "month")
    assert t["rows"][0][0] == "2026-01"
    c = query.compare(conn, "protein_g", "readiness_score", lag_days=0, start="2026-01-01", end="2026-02-28")
    assert c["n_days"] == 39 and c["pearson_r"] > 0.9          # the partial day is excluded
    assert len(c["by_thirds_of_a"]) == 3


def test_metric_names_are_validated(conn):
    with pytest.raises(query.QueryError, match="Unknown metric"):
        query.trend(conn, "kcal; DROP TABLE daily")


def test_run_sql_is_read_only_and_capped(conn, tmp_path):
    path = tmp_path / "ro.db"
    c = db.connect(path); db.migrate(c); seed(c); c.close()
    ro = db.connect(path, readonly=True)
    assert len(query.run_sql(ro, "SELECT * FROM daily", limit=5)["rows"]) == 5
    with pytest.raises(query.QueryError):
        query.run_sql(ro, "DELETE FROM oura_document")
    with pytest.raises(query.QueryError):
        query.run_sql(ro, "SELECT 1; SELECT 2")


def test_run_sql_times_out(conn, monkeypatch):
    monkeypatch.setattr(query, "QUERY_TIMEOUT_S", 0.2)
    with pytest.raises(query.QueryError, match="longer than"):
        query.run_sql(conn, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n")


def test_exercise_progress(conn):
    from tests.test_jefit import FakeJefit, run, session, log, wsets, SQUAT
    sessions = [session(1, "2026-03-02", [log(SQUAT, wsets((225, 5), (235, 3)))]),
                session(2, "2026-04-02", [log(SQUAT, wsets((245, 3)))])]
    run(conn, FakeJefit(sessions), date(2026, 4, 5))
    p = query.exercise_progress(conn, "squat", start="2026-01-01", end="2026-12-31")
    rows = p["results"][0]["rows"]
    assert p["results"][0]["exercise"] == "Squat"
    assert rows[0][:3] == ["2026-03", 2, 235] and rows[1][3] == round(245 * (1 + 3 / 30), 1)


# --- MCP server -------------------------------------------------------------------------

def test_mcp_server_in_process():
    pytest.importorskip("mcp")
    from mcp.server.mcpserver.exceptions import ToolError
    from healthopotamus import mcp_server

    settings.ensure_data_dir()
    c = db.connect(); db.migrate(c); seed(c); c.close()

    async def go():
        tools = await mcp_server.server.list_tools()
        assert {t.name for t in tools} == {"describe_data", "daily_summary", "trend", "compare",
                                           "workouts", "exercise_progress", "run_sql"}
        assert all(t.annotations.read_only_hint for t in tools)
        r = await mcp_server.server.call_tool("trend", {"metric": "readiness_score", "start": "2026-01-01",
                                                        "end": "2026-02-28"})
        assert not r.is_error and "2026-01" in r.content[0].text
        with pytest.raises(ToolError, match="Only queries|readonly|read-only|attempt to write"):
            await mcp_server.server.call_tool("run_sql", {"sql": "DROP TABLE oura_document"})
        assert db.connect().execute("SELECT COUNT(*) FROM oura_document").fetchone()[0] == 40
    asyncio.run(go())


def test_mcp_server_over_stdio(isolated_data_dir):
    """The real thing: start healthopotamus-mcp as a subprocess and talk MCP over stdio."""
    pytest.importorskip("mcp")
    import os
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    settings.ensure_data_dir()
    c = db.connect(); db.migrate(c); seed(c); c.close()
    params = StdioServerParameters(command=sys.executable, args=["-m", "healthopotamus.mcp_server"],
                                   env={**os.environ, "HEALTHOPOTAMUS_DATA_DIR": str(isolated_data_dir)})

    async def go():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                assert "compare" in names
                ok = await session.call_tool("compare", {"metric_a": "protein_g", "metric_b": "readiness_score",
                                                         "start": "2026-01-01", "end": "2026-02-28"})
                assert not ok.is_error and '"n_days": 39' in ok.content[0].text
                bad = await session.call_tool("trend", {"metric": "nope"})
                assert bad.is_error and "Unknown metric" in bad.content[0].text   # message reaches Claude
    asyncio.run(go())
