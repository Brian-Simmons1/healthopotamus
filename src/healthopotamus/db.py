"""SQLite connection and a tiny migration runner (numbered .sql files + PRAGMA user_version)."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from healthopotamus import settings


def connect(path: Path | None = None, *, readonly: bool = False) -> sqlite3.Connection:
    path = path or settings.db_path()
    if readonly:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA journal_mode = WAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrations() -> list[tuple[int, str, str]]:
    """(version, filename, sql) for every bundled migration, in order."""
    out = []
    for f in resources.files("healthopotamus").joinpath("migrations").iterdir():
        m = re.match(r"(\d+)_.*\.sql$", f.name)
        if m:
            out.append((int(m.group(1)), f.name, f.read_text(encoding="utf-8")))
    return sorted(out)


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply pending migrations. Each runs in its own transaction. Returns names applied."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    applied = []
    for version, name, sql in migrations():
        if version <= current:
            continue
        try:
            conn.execute("BEGIN")
            # executescript would COMMIT implicitly; split on ';' at line ends instead.
            for stmt in _statements(sql):
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {version}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        applied.append(name)
    return applied


def _statements(sql: str) -> list[str]:
    sql = re.sub(r"--[^\n]*", "", sql)
    buf, out = [], []
    for line in sql.splitlines(keepends=True):
        buf.append(line)
        if line.rstrip().endswith(";") and sqlite3.complete_statement("".join(buf)):
            stmt = "".join(buf).strip()
            if stmt.strip(";").strip():
                out.append(stmt)
            buf = []
    if "".join(buf).strip():
        raise ValueError(f"Unterminated SQL statement: {''.join(buf)[:80]!r}")
    return out


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
