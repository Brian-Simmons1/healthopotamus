"""Serve the dashboard (`healthopotamus serve`) or write it as a static site (`export-site`).

Standard library only. The server is read-only: it opens the database in read-only mode
and serves a fixed allowlist of bundled files plus `api/dashboard.json`. It listens on
127.0.0.1 by default; pass --host 0.0.0.0 only on a network you trust (there is no login).
"""

from __future__ import annotations

import json
from html import escape
import mimetypes
import shutil
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import urlparse

from healthopotamus import dashboard, db, settings

STATIC = ["index.html", "styles.css", "app.js", "hippo.svg", "fonts/bricolage-grotesque-latin-wght.woff2",
          "fonts/OFL.txt"]
API_PATH = "api/dashboard.json"
TYPES = {".woff2": "font/woff2", ".js": "text/javascript", ".svg": "image/svg+xml"}


def _web_root():
    return resources.files("healthopotamus").joinpath("web")


def _payload_bytes() -> bytes:
    path = settings.db_path()
    if not path.exists():
        raise FileNotFoundError(f"No database at {path}. Run `healthopotamus init` (or `demo`) first.")
    conn = db.connect(path, readonly=True)
    try:
        return json.dumps(dashboard.build(conn), separators=(",", ":")).encode("utf-8")
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "healthopotamus"

    def do_GET(self):  # noqa: N802
        rel = urlparse(self.path).path.lstrip("/") or "index.html"
        try:
            if rel == API_PATH:
                body, ctype = _payload_bytes(), "application/json"
                cache = "no-store"
            elif rel in STATIC:
                body = _web_root().joinpath(rel).read_bytes()
                ctype = TYPES.get(Path(rel).suffix) or mimetypes.guess_type(rel)[0] or "application/octet-stream"
                cache = "no-cache"
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        except FileNotFoundError as e:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, str(e).encode(), "text/plain; charset=utf-8", "no-store")
            return
        self._send(HTTPStatus.OK, body, ctype, cache)

    def _send(self, status, body: bytes, ctype: str, cache: str):
        self.send_response(status)
        textual = ctype.startswith("text/") or ctype in ("application/json", "image/svg+xml")
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if textual and "charset" not in ctype else ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                         "font-src 'self'; connect-src 'self'; frame-ancestors 'self'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # quiet: one line per request is noise for a personal tool
        pass


def serve(host: str = "127.0.0.1", port: int = 8787) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host
    print(f"Dashboard: http://{shown}:{port}/   (Ctrl+C to stop)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def export_site(out_dir: Path, *, base_path: str | None = None, page_url: str | None = None,
                image_url: str | None = None, back_link: str | None = None, back_label: str | None = None) -> Path:
    """Write a self-contained static copy (HTML, assets, data) to out_dir.

    base_path   e.g. "/healthopotamus/": adds <base href> so relative assets and data resolve
                even when the host serves the page without a trailing slash.
    page_url    public URL of the page: canonical link and social-preview tags.
    image_url   social-preview image.
    back_link   adds a link in the header back to the hosting site (back_label is its text).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    root = _web_root()
    for rel in STATIC:
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with resources.as_file(root.joinpath(rel)) as src:
            shutil.copyfile(src, dest)

    head, back = [], ""
    if base_path:
        head.append(f'<base href="{escape(base_path.rstrip("/") + "/", quote=True)}">')
    if page_url:
        u = escape(page_url, quote=True)
        head += [f'<link rel="canonical" href="{u}">', '<meta property="og:type" content="website">',
                 '<meta property="og:title" content="Healthopotamus: one dashboard for sleep, training, food and weight">',
                 '<meta property="og:description" content="An open-source, self-hosted health dashboard. '
                 'This demo runs on made-up data.">', f'<meta property="og:url" content="{u}">']
    if image_url:
        i = escape(image_url, quote=True)
        head += [f'<meta property="og:image" content="{i}">', '<meta name="twitter:card" content="summary_large_image">',
                 f'<meta name="twitter:image" content="{i}">']
    if back_link:
        back = (f'<a class="back-link" href="{escape(back_link, quote=True)}">'
                f'{escape(back_label or "Back")}</a>')
    index = out_dir / "index.html"
    html = index.read_text(encoding="utf-8")
    html = html.replace("<!-- export:head -->", "\n  ".join(head)).replace("<!-- export:backlink -->", back)
    index.write_text(html, encoding="utf-8")
    api = out_dir / API_PATH
    api.parent.mkdir(parents=True, exist_ok=True)
    api.write_bytes(_payload_bytes())
    return out_dir
