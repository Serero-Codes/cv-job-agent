"""Headless Gmail client (no browser session): refresh token -> access token -> REST.

The Node app keeps OAuth tokens only in a cookie session, which a serverless worker
cannot use. Generate a long-lived refresh token once with
``python -m pipeline.scripts.get_gmail_refresh_token`` and store it as GMAIL_REFRESH_TOKEN.
Scope gmail.compose (same as the Node app) allows creating AND sending drafts.
"""
from __future__ import annotations

import base64
import time
from email.message import EmailMessage

import requests

from pipeline.config import settings

_TOKEN = {"value": "", "expires": 0.0}
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailError(RuntimeError):
    pass


def _access_token() -> str:
    if _TOKEN["value"] and _TOKEN["expires"] - 60 > time.time():
        return _TOKEN["value"]
    refresh = settings.current("GMAIL_REFRESH_TOKEN") or settings.GMAIL_REFRESH_TOKEN
    client_id = settings.current("GOOGLE_CLIENT_ID") or settings.GOOGLE_CLIENT_ID
    client_secret = settings.current("GOOGLE_CLIENT_SECRET") or settings.GOOGLE_CLIENT_SECRET
    if not (refresh and client_id and client_secret):
        raise GmailError("Gmail is not connected: set GMAIL_REFRESH_TOKEN in .env "
                         "(run: python -m pipeline.scripts.get_gmail_refresh_token)")
    resp = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }, timeout=20)
    if resp.status_code != 200:
        raise GmailError(f"Token refresh failed: {resp.status_code} {resp.text[:200]}")
    data = resp.json()
    _TOKEN.update(value=data["access_token"], expires=time.time() + data.get("expires_in", 3600))
    return _TOKEN["value"]


def build_raw_message(to: str, subject: str, body: str, pdf: bytes | None,
                      attachment_name: str = "Serero Immanuel Mokwena CV.pdf") -> str:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if pdf:
        msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=attachment_name)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("=")


def _post(path: str, payload: dict) -> dict:
    resp = requests.post(f"{GMAIL_API}/{path}", json=payload,
                         headers={"Authorization": f"Bearer {_access_token()}"}, timeout=60)
    if resp.status_code >= 300:
        raise GmailError(f"Gmail {path} failed: {resp.status_code} {resp.text[:300]}")
    return resp.json()


def create_draft(raw: str) -> dict:
    return _post("drafts", {"message": {"raw": raw}})


def send_draft(draft_id: str) -> dict:
    return _post("drafts/send", {"id": draft_id})
