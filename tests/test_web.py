"""Dashboard payload, web server and static export (synthetic data only)."""

import json
import threading
import urllib.error
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer

import pytest

from healthopotamus import dashboard, db, demo, settings, web


@pytest.fixture
def demo_db():
    settings.ensure_data_dir()
    c = db.connect()
    db.migrate(c)
    demo.generate(c, end=date(2026, 6, 30), days=60, seed=3)
    c.close()


def test_payload_shape(demo_db):
    p = dashboard.build(db.connect(readonly=True))
    assert p["meta"]["dataset"] == "demo" and p["meta"]["last_day"] == "2026-06-30"
    n = len(p["daily"]["day"])
    assert n == 60 and all(len(v) == n for v in p["daily"].values())
    assert p["exercises"] and p["exercises"][0]["points"][0][0] >= "2026-05-02"
    assert {s["key"] for s in p["sources"]} == {"oura", "jefit", "food", "scale"}
    json.dumps(p)  # serialisable


@pytest.fixture
def server(demo_db):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def get(url):
    try:
        with urllib.request.urlopen(url) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, b""


def test_server_serves_page_data_and_nothing_else(server):
    status, headers, body = get(server + "/")
    assert status == 200 and b"Healthopotamus" in body
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    status, headers, body = get(server + "/api/dashboard.json")
    assert status == 200 and json.loads(body)["meta"]["dataset"] == "demo"
    for path in ("/../health.db", "/health.db", "/config.toml", "/secrets/oura_token.json", "/%2e%2e/health.db"):
        assert get(server + path)[0] == 404, path


def test_export_site(demo_db, tmp_path):
    out = web.export_site(tmp_path / "site")
    for rel in web.STATIC + [web.API_PATH]:
        assert (out / rel).exists(), rel
    assert json.loads((out / web.API_PATH).read_text(encoding="utf-8"))["meta"]["dataset"] == "demo"


def test_export_site_options(demo_db, tmp_path):
    out = web.export_site(tmp_path / "site", base_path="/healthopotamus", page_url="https://example.com/healthopotamus/",
                          image_url="https://example.com/x.png", back_link="https://example.com/projects",
                          back_label='Back to <example>')
    html = (out / "index.html").read_text(encoding="utf-8")
    assert '<base href="/healthopotamus/">' in html
    assert '<link rel="canonical" href="https://example.com/healthopotamus/">' in html
    assert 'og:image" content="https://example.com/x.png"' in html
    assert '<a class="back-link" href="https://example.com/projects">Back to &lt;example&gt;</a>' in html
    assert "export:" not in html                                       # markers all replaced
    plain = (web.export_site(tmp_path / "plain") / "index.html").read_text(encoding="utf-8")
    assert "<base" not in plain and "back-link" not in plain and "export:" not in plain
