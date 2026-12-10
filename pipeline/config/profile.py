"""Candidate profile (master CV + CV tracks + current docx summaries).

Single source of truth stays in the existing app: ``server.js`` (MASTER_CV, CV_TRACKS)
and ``templates/*.docx`` (current Professional Summary). This module reads them
read-only. For serverless deploys, run ``python -m pipeline.scripts.export_profile``
to snapshot them into ``pipeline/config/profile.json`` which ships with the function.
"""
from __future__ import annotations

import html
import json
import re
import zipfile
from functools import lru_cache
from pathlib import Path

from pipeline.config import settings

ROOT_DIR = Path(__file__).resolve().parents[2]
SERVER_JS = ROOT_DIR / "server.js"
PROFILE_JSON = Path(__file__).resolve().parent / "profile.json"


def _extract_master_cv(js: str) -> str:
    match = re.search(r"const\s+MASTER_CV\s*=\s*`([\s\S]*?)`;", js)
    if not match:
        raise ValueError("MASTER_CV not found in server.js")
    return match.group(1).strip()


def _extract_tracks(js: str) -> list[dict]:
    block = re.search(r"const\s+CV_TRACKS\s*=\s*\[([\s\S]*?)\];", js)
    if not block:
        raise ValueError("CV_TRACKS not found in server.js")
    tracks = []
    for obj in re.finditer(r"\{([\s\S]*?)\}", block.group(1)):
        body = obj.group(1)
        fields = dict(re.findall(r"(\w+)\s*:\s*'((?:[^'\\]|\\.)*)'", body))
        if "filename" in fields:
            tracks.append(
                {"key": fields.get("key", ""), "filename": fields["filename"], "focus": fields.get("focus", "")}
            )
    return tracks


def extract_docx_summary(docx_path: Path) -> str:
    """Python port of extractSummaryFromDocx() in server.js."""
    with zipfile.ZipFile(docx_path) as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
    heading = xml.find("PROFESSIONAL SUMMARY")
    if heading == -1:
        return ""
    heading_end = xml.find("</w:p>", heading)
    start = xml.find("<w:p>", heading_end)
    end = xml.find("</w:p>", start)
    if start == -1 or end == -1:
        return ""
    para = xml[start:end]
    return "".join(html.unescape(t) for t in re.findall(r"<w:t[^>]*>([\s\S]*?)</w:t>", para))


def build_profile() -> dict:
    js = SERVER_JS.read_text(encoding="utf-8")
    tracks = _extract_tracks(js)
    templates = Path(settings.TEMPLATES_DIR)
    for track in tracks:
        path = templates / track["filename"]
        track["currentSummary"] = extract_docx_summary(path) if path.exists() else ""
    return {"masterCv": _extract_master_cv(js), "tracks": tracks}


@lru_cache(maxsize=1)
def load_profile() -> dict:
    if PROFILE_JSON.exists():
        return json.loads(PROFILE_JSON.read_text(encoding="utf-8"))
    if SERVER_JS.exists():
        return build_profile()
    raise FileNotFoundError(
        "No profile available. Run `python -m pipeline.scripts.export_profile` before deploying."
    )
