"""Render the tailored CV PDF by calling the EXISTING Node server.

POST {CV_RENDER_URL}/api/preview-cv  {selectedCvFile, approvedSummary}  -> application/pdf

This reuses server.js's docx-edit + LibreOffice + PDF-link pipeline unchanged, so the
serverless worker never needs LibreOffice in its own runtime.
"""
from __future__ import annotations

import requests

from pipeline.config import settings


class CvRenderError(RuntimeError):
    pass


def render_cv_pdf(selected_cv_file: str, approved_summary: str) -> bytes:
    url = f"{settings.CV_RENDER_URL}/api/preview-cv"
    try:
        resp = requests.post(
            url,
            json={"selectedCvFile": selected_cv_file, "approvedSummary": approved_summary},
            timeout=settings.CV_RENDER_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise CvRenderError(f"CV render service unreachable at {url}: {exc}") from exc
    if resp.status_code != 200 or not resp.headers.get("Content-Type", "").startswith("application/pdf"):
        raise CvRenderError(f"CV render failed ({resp.status_code}): {resp.text[:300]}")
    if not resp.content.startswith(b"%PDF"):
        raise CvRenderError("CV render returned a non-PDF body")
    return resp.content
