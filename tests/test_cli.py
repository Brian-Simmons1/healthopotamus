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


def test_sync_log_captures_output_and_crashes(tmp_path, monkeypatch):
    log = tmp_path / "sync.log"
    cli.main(["init"])
    # nothing configured -> error message goes to the log, not the console
    assert cli.main(["sync", "--log", str(log)]) == 1
    text = log.read_text(encoding="utf-8")
    assert "No sources configured" in text and "=== exit 1 ===" in text

    # an unexpected crash is logged with its traceback instead of vanishing
    monkeypatch.setattr(cli, "_sync", lambda args: 1 / 0)
    assert cli.main(["sync", "--log", str(log)]) == 1
    assert "ZeroDivisionError" in log.read_text(encoding="utf-8")


def test_sync_log_rotates(tmp_path, monkeypatch):
    log = tmp_path / "sync.log"
    log.write_text("x" * 2_000_000, encoding="utf-8")
    monkeypatch.setattr(cli, "_sync", lambda args: 0)
    cli.main(["sync", "--log", str(log)])
    assert (tmp_path / "sync.log.1").stat().st_size == 2_000_000
    assert log.stat().st_size < 1000
