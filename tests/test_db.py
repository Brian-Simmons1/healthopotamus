from healthopotamus import db


def test_migrate_is_idempotent(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert version == max(v for v, _, _ in db.migrations())
    assert db.migrate(conn) == []


def test_views_exist_and_are_queryable(conn):
    for view in ["daily", "oura_daily", "oura_main_sleep", "oura_sleep_period",
                 "oura_daily_readiness", "oura_daily_activity", "oura_workout"]:
        conn.execute(f"SELECT * FROM {view}").fetchall()


def test_readonly_connection_rejects_writes(tmp_path):
    path = tmp_path / "ro.db"
    c = db.connect(path)
    db.migrate(c)
    c.close()
    ro = db.connect(path, readonly=True)
    try:
        ro.execute("DELETE FROM ingest_run")
    except Exception as e:
        assert "readonly" in str(e).lower()
    else:
        raise AssertionError("write succeeded on a read-only connection")
