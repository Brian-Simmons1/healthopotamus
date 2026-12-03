"""File imports. Fixtures are synthetic."""

from pathlib import Path

import pytest

from healthopotamus import settings
from healthopotamus.sources import files

FIX = Path(__file__).parent / "fixtures"


def test_cronometer_daily_import(conn):
    r = files.import_file(conn, FIX / "cronometer_dailysummary.csv")
    assert r == {"source": "cronometer", "kind": "daily_summary", "rows": 3,
                 "first_day": "2026-11-01", "last_day": "2026-11-04"}
    row = conn.execute("SELECT * FROM nutrition_day WHERE day = '2026-11-01'").fetchone()
    assert row["kcal"] == 2100.5 and row["protein_g"] == 150.25 and row["completed"] == 1
    # blank cells are "not tracked" -> NULL, never 0
    row = conn.execute("SELECT caffeine_mg, alcohol_g FROM nutrition_day WHERE day = '2026-11-02'").fetchone()
    assert row["caffeine_mg"] is None and row["alcohol_g"] is None
    # original kept in the data dir
    assert list((settings.data_dir() / "raw" / "cronometer").glob("*_cronometer_dailysummary.csv"))


def test_reimport_replaces_rows_not_duplicates(conn, tmp_path):
    files.import_file(conn, FIX / "cronometer_dailysummary.csv")
    newer = tmp_path / "dailysummary.csv"
    text = (FIX / "cronometer_dailysummary.csv").read_text(encoding="utf-8")
    newer.write_text(text.replace("2026-11-04,2500.00", "2026-11-04,2600.00"), encoding="utf-8")
    files.import_file(conn, newer)
    assert conn.execute("SELECT COUNT(*) FROM cronometer_daily").fetchone()[0] == 3
    assert conn.execute("SELECT kcal FROM nutrition_day WHERE day='2026-11-04'").fetchone()[0] == 2600
    assert conn.execute("SELECT COUNT(*) FROM import_file").fetchone()[0] == 2


def test_daily_view_merges_oura_and_nutrition(conn):
    import json
    conn.execute("INSERT INTO oura_document VALUES ('daily_sleep','x','2026-11-01',?, 'now')",
                 (json.dumps({"id": "x", "day": "2026-11-01", "score": 81}),))
    conn.execute("INSERT INTO oura_document VALUES ('daily_sleep','y','2026-11-03',?, 'now')",
                 (json.dumps({"id": "y", "day": "2026-11-03", "score": 70}),))
    files.import_file(conn, FIX / "cronometer_dailysummary.csv")
    rows = {r["day"]: r for r in conn.execute("SELECT * FROM daily")}
    assert set(rows) == {"2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"}
    assert rows["2026-11-01"]["sleep_score"] == 81 and rows["2026-11-01"]["kcal"] == 2100.5
    assert rows["2026-11-03"]["kcal"] is None            # Oura only
    assert rows["2026-11-02"]["sleep_score"] is None     # nutrition only


def test_unrecognized_file(conn, tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(files.UnrecognizedFile):
        files.import_file(conn, f)


def test_scale_import_first_weigh_in_per_day(conn):
    r = files.import_file(conn, FIX / "scale_bodyfat.csv")
    assert r["source"] == "scale" and r["rows"] == 3
    assert (r["first_day"], r["last_day"]) == ("2026-11-01", "2026-11-02")
    # day-month-year parsed correctly; morning reading wins over the evening one
    d = conn.execute("SELECT * FROM body_day WHERE day = '2026-11-02'").fetchone()
    assert d["measured_at"] == "2026-11-02T06:30:00" and d["weigh_ins"] == 2
    assert d["weight_lb"] == 180.0 and d["weight_kg"] == 81.65
    assert d["body_fat_pct"] == 19.8 and d["lean_mass_lb"] == 144.4
    assert d["body_type"] == "Average"                     # trailing space trimmed
    row = conn.execute("SELECT weight_lb, body_fat_pct FROM daily WHERE day = '2026-11-01'").fetchone()
    assert tuple(row) == (181.0, 20.1)
    # re-import is idempotent
    files.import_file(conn, FIX / "scale_bodyfat.csv")
    assert conn.execute("SELECT COUNT(*) FROM scale_measurement").fetchone()[0] == 3


def test_scale_rejects_unknown_unit(conn, tmp_path):
    f = tmp_path / "BodyFatScale.csv"
    text = (FIX / "scale_bodyfat.csv").read_text(encoding="utf-8").replace(",lb,", ",st,", 1)
    f.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="unit"):
        files.import_file(conn, f)
    assert conn.execute("SELECT COUNT(*) FROM scale_measurement").fetchone()[0] == 0   # all or nothing
