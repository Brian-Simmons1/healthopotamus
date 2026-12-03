"""Import export files (CSV). Each file type is recognised from its header row.

Supported:
  * Cronometer "Daily Nutrition" export (dailysummary.csv)

Every imported file is copied, unchanged, into <data dir>/raw/<source>/ and recorded in
`import_file` by content hash, so the database can always be rebuilt from the originals.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from healthopotamus import db, settings


class UnrecognizedFile(ValueError):
    pass


@dataclass
class Importer:
    source: str
    kind: str
    matches: Callable[[list[str]], bool]
    load: Callable[[sqlite3.Connection, list[dict], str], tuple[int, str | None, str | None]]


# --- Cronometer --------------------------------------------------------------------------

def _is_cronometer_daily(header: list[str]) -> bool:
    return bool(header) and header[0] == "Date" and "Energy (kcal)" in header and "Completed" in header


def _num(v: str):
    v = (v or "").strip()
    if v == "":
        return None          # blank = not tracked; never coerce to 0
    try:
        return float(v)
    except ValueError:
        return v


def _load_cronometer_daily(conn, rows: list[dict], sha: str):
    now = db.now_utc()
    days = []
    for r in rows:
        day = r["Date"].strip()
        data = {k: (r[k].strip().lower() == "true" if k == "Completed" else _num(r[k]))
                for k in r if k and k != "Date"}
        conn.execute(
            """INSERT INTO cronometer_daily (day, data, file_sha256, imported_at) VALUES (?, ?, ?, ?)
               ON CONFLICT (day) DO UPDATE SET
                   data = excluded.data, file_sha256 = excluded.file_sha256, imported_at = excluded.imported_at""",
            (day, json.dumps(data), sha, now),
        )
        days.append(day)
    return len(days), min(days, default=None), max(days, default=None)


IMPORTERS = [
    Importer("cronometer", "daily_summary", _is_cronometer_daily, _load_cronometer_daily),
]


# --- entry point -------------------------------------------------------------------------

def import_file(conn: sqlite3.Connection, path: Path) -> dict:
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    imp = next((i for i in IMPORTERS if i.matches(header)), None)
    if not imp:
        raise UnrecognizedFile(
            f"Don't recognise {path.name} (columns start: {', '.join(header[:5])}). "
            "Supported: Cronometer daily nutrition export."
        )
    rows = list(reader)

    dest_dir = settings.data_dir() / "raw" / imp.source
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{sha[:12]}_{path.name}"
    if not dest.exists():
        shutil.copyfile(path, dest)

    with conn:  # one transaction: the whole file imports, or none of it does
        conn.execute(
            """INSERT INTO import_file (sha256, source, kind, original_name, stored_path, rows, imported_at)
               VALUES (?, ?, ?, ?, ?, 0, ?)
               ON CONFLICT (sha256) DO UPDATE SET imported_at = excluded.imported_at""",
            (sha, imp.source, imp.kind, path.name, str(dest), db.now_utc()),
        )
        n, first, last = imp.load(conn, rows, sha)
        conn.execute(
            "UPDATE import_file SET rows = ?, first_day = ?, last_day = ? WHERE sha256 = ?",
            (n, first, last, sha),
        )
    return {"source": imp.source, "kind": imp.kind, "rows": n, "first_day": first, "last_day": last}
