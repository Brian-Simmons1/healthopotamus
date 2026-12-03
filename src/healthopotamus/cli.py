"""Command line: healthopotamus init | oura login | sync | import | demo | serve | export-site | status | sql."""

from __future__ import annotations

import argparse
import sqlite3
import sys

from healthopotamus import db, settings


def cmd_init(args) -> int:
    cfg = settings.ensure_data_dir()
    with db.connect() as conn:
        applied = db.migrate(conn)
        settings.apply_db_settings(conn, settings.load_config())
    print(f"Data directory: {settings.data_dir()}")
    print(f"Config:         {cfg}")
    print(f"Database:       {settings.db_path()}" + (f"  (applied {', '.join(applied)})" if applied else ""))
    return 0


def cmd_oura_login(args) -> int:
    from healthopotamus.sources import oura_auth
    settings.ensure_data_dir()
    cfg = settings.load_config().oura
    oura_auth.login(cfg, open_browser=not args.no_browser)
    print("Connected to Oura. Token saved in", settings.secrets_dir())
    return 0


LOG_MAX_BYTES = 1_000_000


def cmd_sync(args) -> int:
    if not args.log:
        return _sync(args)
    # Scheduled runs (pythonw, no console): send all output, including crashes, to a log file.
    import contextlib
    import traceback
    from datetime import datetime
    from pathlib import Path
    log = Path(args.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists() and log.stat().st_size > LOG_MAX_BYTES:
        log.replace(log.with_name(log.name + ".1"))      # keep one previous log
    with open(log, "a", encoding="utf-8") as f, contextlib.redirect_stdout(f), contextlib.redirect_stderr(f):
        print(f"=== {datetime.now().isoformat(timespec='seconds')} sync ===")
        try:
            code = _sync(args)
        except Exception:
            traceback.print_exc()
            code = 1
        print(f"=== exit {code} ===\n")
    return code


def _sync(args) -> int:
    from healthopotamus.sources import jefit, oura, oura_auth
    settings.ensure_data_dir()
    cfg = settings.load_config()
    available = {"oura": bool(cfg.oura.client_id), "jefit": bool(cfg.jefit.token)}
    sources = args.sources or [name for name, on in available.items() if on]
    unknown = set(sources) - set(available)
    if unknown:
        print(f"Unknown source(s): {', '.join(sorted(unknown))}. Available: {', '.join(available)}", file=sys.stderr)
        return 2
    if not sources:
        print("No sources configured. Fill in [oura] and/or [jefit] in", settings.config_path(), file=sys.stderr)
        return 1
    failed = []
    with db.connect() as conn:
        db.migrate(conn)
        settings.apply_db_settings(conn, settings.load_config())
        for name in sources:
            print(f"Syncing {name}" + (" (full)" if args.full else "") + " ...")
            try:
                if name == "oura":
                    oura.sync(conn, cfg.oura, full=args.full)
                else:
                    jefit.sync(conn, cfg.jefit, full=args.full)
            except (oura.OuraApiError, oura_auth.OuraAuthError, jefit.JefitApiError) as e:
                # One source failing shouldn't stop the others.
                print(f"error: {e}", file=sys.stderr)
                failed.append(name)
    return 1 if failed else 0


def cmd_import(args) -> int:
    from pathlib import Path
    from healthopotamus.sources import files
    settings.ensure_data_dir()
    status = 0
    with db.connect() as conn:
        db.migrate(conn)
        settings.apply_db_settings(conn, settings.load_config())
        for f in args.files:
            try:
                r = files.import_file(conn, Path(f))
            except (ValueError, FileNotFoundError) as e:   # includes UnrecognizedFile, bad rows
                print(f"error: {e}", file=sys.stderr)
                status = 1
                continue
            print(f"Imported {Path(f).name}: {r['source']} {r['kind']}, {r['rows']} rows, "
                  f"{r['first_day']} -> {r['last_day']}")
    return status


def cmd_demo(args) -> int:
    from datetime import date
    from healthopotamus import demo
    settings.ensure_data_dir()
    with db.connect() as conn:
        db.migrate(conn)
        settings.apply_db_settings(conn, settings.load_config())
        try:
            counts = demo.generate(conn, end=date.fromisoformat(args.end) if args.end else None,
                                   days=args.days, seed=args.seed)
        except demo.DemoRefused as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    print(f"Demo data written to {settings.db_path()}")
    print(f"  {counts['days']} days, {counts['workouts']} workouts, {counts['food_days']} food-log days, "
          f"{counts['weigh_ins']} weigh-ins. All synthetic.")
    return 0


def cmd_serve(args) -> int:
    from healthopotamus import web
    if not settings.db_path().exists():
        print(f"No database at {settings.db_path()}. Run `healthopotamus init` (or `demo`) first.", file=sys.stderr)
        return 1
    web.serve(args.host, args.port)
    return 0


def cmd_export_site(args) -> int:
    from pathlib import Path
    from healthopotamus import web
    out = web.export_site(Path(args.out), base_path=args.base_path, page_url=args.page_url,
                          image_url=args.image_url, back_link=args.back_link, back_label=args.back_label)
    print(f"Static dashboard written to {out}")
    print("It contains your data. Publish only a demo build (see `healthopotamus demo`).")
    return 0


def cmd_status(args) -> int:
    if not settings.db_path().exists():
        print("No database yet. Run: healthopotamus init")
        return 1
    with db.connect(readonly=True) as conn:
        print(f"Database: {settings.db_path()}\n")
        print("Last runs:")
        for r in conn.execute(
            "SELECT source, started_at, status FROM ingest_run ORDER BY id DESC LIMIT 5"
        ):
            print(f"  {r['started_at']}  {r['source']:<8} {r['status']}")
        print("\nOura documents:")
        for r in conn.execute(
            "SELECT endpoint, COUNT(*) n, MIN(day) first, MAX(day) last "
            "FROM oura_document GROUP BY endpoint ORDER BY endpoint"
        ):
            print(f"  {r['endpoint']:<26} {r['n']:>6}  {r['first']} -> {r['last']}")
        print("\nJefit workouts:")
        r = conn.execute("SELECT COUNT(*) n, MIN(day) first, MAX(day) last FROM jefit_session").fetchone()
        print(f"  {'sessions':<26} {r['n']:>6}  {r['first']} -> {r['last']}")
        print("\nImported files:")
        for r in conn.execute(
            "SELECT source, kind, original_name, rows, first_day, last_day, imported_at "
            "FROM import_file ORDER BY imported_at DESC LIMIT 10"
        ):
            print(f"  {r['imported_at'][:10]}  {r['source']:<10} {r['kind']:<14} {r['rows']:>5} rows  "
                  f"{r['first_day']} -> {r['last_day']}  ({r['original_name']})")
    return 0


def cmd_sql(args) -> int:
    """Run a read-only query. The connection itself is read-only, so writes are impossible."""
    with db.connect(readonly=True) as conn:
        try:
            cur = conn.execute(args.query)
        except sqlite3.Error as e:
            print(f"SQL error: {e}", file=sys.stderr)
            return 1
        cols = [c[0] for c in cur.description or []]
        rows = cur.fetchmany(args.limit)
    if not cols:
        return 0
    widths = [max(len(c), *(len(_fmt(r[i])) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(_fmt(v).ljust(w) for v, w in zip(r, widths)))
    return 0


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="healthopotamus", description=__doc__)
    p.add_argument("--data-dir", metavar="DIR",
                   help="use this data directory instead of the default (same as HEALTHOPOTAMUS_DATA_DIR)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create the data directory, config and database").set_defaults(func=cmd_init)

    po = sub.add_parser("oura", help="Oura account commands")
    osub = po.add_subparsers(dest="oura_cmd", required=True)
    pl = osub.add_parser("login", help="connect your Oura account (one time)")
    pl.add_argument("--no-browser", action="store_true",
                    help="print the URL and paste the redirect back (for headless machines)")
    pl.set_defaults(func=cmd_oura_login)

    ps = sub.add_parser("sync", help="pull new data from API sources")
    ps.add_argument("sources", nargs="*", metavar="SOURCE", help="oura, jefit (default: every configured source)")
    ps.add_argument("--full", action="store_true", help="re-fetch all history, not just recent days")
    ps.add_argument("--log", metavar="FILE",
                    help="append all output (and any crash) to FILE instead of the console; for scheduled runs")
    ps.set_defaults(func=cmd_sync)

    pi = sub.add_parser("import", help="import export files (e.g. Cronometer dailysummary.csv)")
    pi.add_argument("files", nargs="+")
    pi.set_defaults(func=cmd_import)

    pd = sub.add_parser("demo", help="fill a SEPARATE data dir with realistic synthetic data "
                                     "(use with --data-dir; refuses to touch real data)")
    pd.add_argument("--days", type=int, default=730)
    pd.add_argument("--end", metavar="YYYY-MM-DD", help="last day of the demo (default: today)")
    pd.add_argument("--seed", type=int, default=42)
    pd.set_defaults(func=cmd_demo)

    pw = sub.add_parser("serve", help="open the dashboard in your browser (read-only)")
    pw.add_argument("--host", default="127.0.0.1", help="default 127.0.0.1 (this computer only)")
    pw.add_argument("--port", type=int, default=8787)
    pw.set_defaults(func=cmd_serve)

    px = sub.add_parser("export-site", help="write the dashboard and its data as a static site")
    px.add_argument("out", metavar="DIR")
    px.add_argument("--base-path", help='URL path the site is hosted under, e.g. "/healthopotamus/"')
    px.add_argument("--page-url", help="public URL of the page (canonical + social preview)")
    px.add_argument("--image-url", help="social preview image URL")
    px.add_argument("--back-link", help="add a header link back to the hosting site")
    px.add_argument("--back-label", default="Back", help="text for --back-link")
    px.set_defaults(func=cmd_export_site)

    sub.add_parser("status", help="show what's in the database").set_defaults(func=cmd_status)

    pq = sub.add_parser("sql", help="run a read-only SQL query")
    pq.add_argument("query")
    pq.add_argument("--limit", type=int, default=100)
    pq.set_defaults(func=cmd_sql)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.data_dir:
        import os
        os.environ["HEALTHOPOTAMUS_DATA_DIR"] = args.data_dir
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # show a clean message for expected failures
        from healthopotamus.sources.oura import OuraApiError
        from healthopotamus.sources.oura_auth import OuraAuthError
        from healthopotamus.sources.jefit import JefitApiError
        if isinstance(e, (OuraApiError, OuraAuthError, JefitApiError)):
            print(f"error: {e}", file=sys.stderr)
            return 1
        raise
