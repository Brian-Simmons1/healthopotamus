import pytest

from healthopotamus import db


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    """Every test gets its own data dir, so tests can never touch real data."""
    monkeypatch.setenv("HEALTHOPOTAMUS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("OURA_CLIENT_ID", raising=False)
    monkeypatch.delenv("OURA_CLIENT_SECRET", raising=False)
    return tmp_path / "data"


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.migrate(c)
    yield c
    c.close()
