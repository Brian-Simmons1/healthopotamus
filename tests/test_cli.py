"""End-to-end CLI smoke tests against an isolated data dir."""

from pathlib import Path

from healthopotamus import cli

FIX = Path(__file__).parent / "fixtures"


def test_init_import_status_sql(capsys):
    assert cli.main(["init"]) == 0
    assert cli.main(["import", str(FIX / "cronometer_dailysummary.csv")]) == 0
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "Imported files:" in out and "cronometer" in out
    assert cli.main(["sql", "SELECT COUNT(*) n FROM daily"]) == 0
    assert capsys.readouterr().out.strip().endswith("3")


def test_sql_cannot_write():
    cli.main(["init"])
    assert cli.main(["sql", "DELETE FROM ingest_run"]) == 1


def test_import_unknown_file_returns_error(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("a,b\n1,2\n", encoding="utf-8")
    cli.main(["init"])
    assert cli.main(["import", str(f)]) == 1
