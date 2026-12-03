"""Oura OAuth2 (authorization code + PKCE).

Oura retired personal access tokens in Dec 2025, so even a single-user setup needs its own
registered API application. Key facts from https://cloud.ouraring.com/docs/authentication:

  * authorize:  https://cloud.ouraring.com/oauth/authorize
  * token:      https://api.ouraring.com/oauth/token  (form-encoded POST)
  * refresh tokens are SINGLE-USE: each refresh returns a new one and invalidates the old.
    We therefore persist the new token atomically before using it.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import threading
import time
import urllib.parse
import webbrowser
from typing import Callable

from healthopotamus import net, settings
from healthopotamus.settings import OuraConfig

AUTHORIZE_URL = "https://cloud.ouraring.com/oauth/authorize"
TOKEN_URL = "https://api.ouraring.com/oauth/token"
# No `scope` parameter: Oura then requests every scope enabled on the API application, so
# the checkboxes on the app's settings page are the single place to choose what is shared.
# (The app form offers scopes, e.g. stress, that the published spec doesn't list yet.)
TOKEN_FILE = "oura_token.json"
REFRESH_MARGIN_S = 300  # refresh a little before expiry


class OuraAuthError(RuntimeError):
    pass


# --- login (one time, interactive) -----------------------------------------------------

def build_authorize_url(cfg: OuraConfig, state: str, code_challenge: str) -> str:
    q = {
        "response_type": "code",
        "client_id": cfg.client_id,
        "redirect_uri": cfg.redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(q)}"


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def login(cfg: OuraConfig, *, open_browser: bool = True,
          prompt: Callable[[str], str] = input) -> dict:
    """Run the browser consent flow and store the resulting token. Returns the token record.

    With open_browser=False (e.g. on a headless Pi) the URL is printed and the user pastes
    back the full URL their browser was redirected to, even if that page failed to load.
    """
    _require_client(cfg)
    state = secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    url = build_authorize_url(cfg, state, challenge)

    if open_browser:
        params = _wait_for_callback(cfg.redirect_uri, url)
    else:
        print("Open this URL in any browser and approve access:\n\n" + url + "\n")
        pasted = prompt("Paste the full URL you were redirected to: ").strip()
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(pasted).query))

    if params.get("error"):
        raise OuraAuthError(f"Oura returned error: {params['error']}")
    if params.get("state") != state:
        raise OuraAuthError("State mismatch in OAuth callback; aborting (possible CSRF).")
    if not params.get("code"):
        raise OuraAuthError("No authorization code in callback.")

    tok = _token_request(cfg, {
        "grant_type": "authorization_code",
        "code": params["code"],
        "redirect_uri": cfg.redirect_uri,
        "code_verifier": verifier,
    })
    return tok


def _wait_for_callback(redirect_uri: str, authorize_url: str, timeout_s: int = 300) -> dict:
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.hostname not in ("localhost", "127.0.0.1"):
        raise OuraAuthError("Browser login needs a localhost redirect_uri; use --no-browser instead.")
    result: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlparse(self.path)
            if u.path != parsed.path:
                self.send_response(404)
                self.end_headers()
                return
            result.update(urllib.parse.parse_qsl(u.query))
            ok = "code" in result
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Oura connected. You can close this tab." if ok else "Oura login failed. Check the terminal."
            self.wfile.write(f"<html><body><p>{msg}</p></body></html>".encode())
            done.set()

        def log_message(self, *args):  # keep the terminal quiet
            pass

    server = http.server.HTTPServer((parsed.hostname, parsed.port or 80), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        print("Opening your browser to authorize Oura. If it doesn't open, visit:\n" + authorize_url)
        webbrowser.open(authorize_url)
        if not done.wait(timeout_s):
            raise OuraAuthError("Timed out waiting for the Oura redirect.")
    finally:
        server.shutdown()
    return result


# --- access tokens (every sync) --------------------------------------------------------

def get_access_token(cfg: OuraConfig, *, force_refresh: bool = False) -> str:
    tok = settings.read_secret_json(TOKEN_FILE)
    if not tok:
        raise OuraAuthError("Not connected to Oura yet. Run: healthopotamus oura login")
    if force_refresh or time.time() >= tok.get("expires_at", 0) - REFRESH_MARGIN_S:
        tok = refresh(cfg, tok)
    return tok["access_token"]


def refresh(cfg: OuraConfig, tok: dict) -> dict:
    _require_client(cfg)
    return _token_request(cfg, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})


def _token_request(cfg: OuraConfig, form: dict) -> dict:
    form = {**form, "client_id": cfg.client_id, "client_secret": cfg.client_secret}
    r = net.request("POST", TOKEN_URL, form=form)
    if r.status != 200:
        hint = ""
        if form["grant_type"] == "refresh_token" and r.status in (400, 401):
            hint = " The refresh token may have been used already; run: healthopotamus oura login"
        raise OuraAuthError(f"Token request failed ({r.status}): {r.body[:300]!r}.{hint}")
    body = r.json()
    record = {
        "access_token": body["access_token"],
        "refresh_token": body["refresh_token"],
        "expires_at": int(time.time()) + int(body.get("expires_in", 0)),
        "obtained_at": int(time.time()),
    }
    settings.write_secret_json(TOKEN_FILE, record)  # persist BEFORE anyone uses it
    return record


def _require_client(cfg: OuraConfig) -> None:
    if not cfg.client_id or not cfg.client_secret:
        raise OuraAuthError(
            f"Oura client_id/client_secret missing. Set them in {settings.config_path()} "
            "(or OURA_CLIENT_ID / OURA_CLIENT_SECRET)."
        )
