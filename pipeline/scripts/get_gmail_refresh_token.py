"""One-time helper: obtain a long-lived Gmail refresh token for the headless worker.

Reuses the existing OAuth web client (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET) and the
redirect URI the Node app already registers for local dev:
    http://localhost:3000/auth/google/callback
so no Google Cloud console change is needed. Stop the Node server first (port 3000).

  python -m pipeline.scripts.get_gmail_refresh_token
  -> paste the printed value into GMAIL_REFRESH_TOKEN (pipeline/.env or Lambda secret)

Note: while the OAuth consent screen is in "Testing" mode Google expires refresh tokens
after 7 days. Publish the app (or re-run this weekly) for a durable token.
"""
from __future__ import annotations

import http.server
import secrets
import threading
import urllib.parse
import webbrowser

import requests

from pipeline.config import settings

PORT = 3000
REDIRECT_PATH = "/auth/google/callback"
SCOPE = "https://www.googleapis.com/auth/gmail.compose"


def main() -> int:
    if not (settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET):
        print("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET missing from .env")
        return 1
    redirect_uri = f"http://localhost:{PORT}{REDIRECT_PATH}"
    state = secrets.token_urlsafe(16)
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != REDIRECT_PATH:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("state", [""])[0] != state:
                result["error"] = "state mismatch"
            else:
                result["code"] = qs.get("code", [""])[0]
                result["error"] = qs.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and return to the terminal.")
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def log_message(self, *args):  # silence
            pass

    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": settings.GOOGLE_CLIENT_ID, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
    })
    server = http.server.HTTPServer(("localhost", PORT), Handler)
    print("Opening browser for Google consent. If it doesn't open, visit:\n", auth_url)
    webbrowser.open(auth_url)
    server.serve_forever()

    if not result.get("code"):
        print("Authorization failed:", result.get("error"))
        return 1
    tokens = requests.post("https://oauth2.googleapis.com/token", data={
        "code": result["code"], "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET, "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }, timeout=20).json()
    if "refresh_token" not in tokens:
        print("No refresh_token returned:", {k: v for k, v in tokens.items() if "token" not in k})
        return 1
    print("\nGMAIL_REFRESH_TOKEN=" + tokens["refresh_token"])
    print("\nStore this as a secret. Do not commit it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
