"""Generic extraction helpers: schema.org JobPosting JSON-LD, emails, clean text."""
from __future__ import annotations

import html
import json
import re

from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IGNORED_EMAIL_PARTS = ("noreply", "no-reply", "example.", "sentry", "wixpress", "@2x", ".png", ".jpg")


def clean_text(raw_html: str, limit: int = 8000) -> str:
    text = BeautifulSoup(html.unescape(raw_html or ""), "html.parser").get_text("\n")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:limit]


def find_emails(text: str) -> list[str]:
    seen: list[str] = []
    for email in EMAIL_RE.findall(text or ""):
        e = email.strip(".").lower()
        if any(p in e for p in _IGNORED_EMAIL_PARTS) or e in seen:
            continue
        seen.append(e)
    return seen


def _iter_ld_nodes(data):
    if isinstance(data, list):
        for item in data:
            yield from _iter_ld_nodes(item)
    elif isinstance(data, dict):
        if "@graph" in data:
            yield from _iter_ld_nodes(data["@graph"])
        yield data


def _type_matches(node: dict, wanted: str) -> bool:
    t = node.get("@type")
    return t == wanted or (isinstance(t, list) and wanted in t)


def job_postings_from_jsonld(soup: BeautifulSoup) -> list[dict]:
    """Return normalised dicts for every schema.org JobPosting on the page."""
    out = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text() or ""
        if "JobPosting" not in raw:
            continue
        try:
            data = json.loads(raw.strip())
        except json.JSONDecodeError:
            # Some sites emit trailing commas / control chars; try a light repair
            try:
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", raw.strip()), strict=False)
            except json.JSONDecodeError:
                continue
        for node in _iter_ld_nodes(data):
            if _type_matches(node, "JobPosting"):
                out.append(normalise_jobposting(node))
    return out


def _location_text(job_location) -> str:
    locs = job_location if isinstance(job_location, list) else [job_location]
    names = []
    for loc in locs:
        if not isinstance(loc, dict):
            continue
        addr = loc.get("address") or {}
        if isinstance(addr, str):
            names.append(addr)
            continue
        parts = [addr.get("addressLocality"), addr.get("addressRegion")]
        names.append(", ".join(p for p in parts if p))
    return " | ".join(n for n in names if n)


def normalise_jobposting(node: dict) -> dict:
    org = node.get("hiringOrganization") or {}
    salary = node.get("baseSalary") or {}
    salary_value = ""
    if isinstance(salary, dict):
        val = salary.get("value")
        salary_value = str(val.get("value") or val.get("minValue") or "") if isinstance(val, dict) else str(val or "")
    description = clean_text(node.get("description", ""))
    location = _location_text(node.get("jobLocation"))
    if node.get("jobLocationType") == "TELECOMMUTE":
        location = (location + " | Remote").strip(" |")
    return {
        "title": html.unescape(str(node.get("title", ""))).strip(),
        "company": org.get("name", "") if isinstance(org, dict) else str(org),
        "location": location,
        "description": description,
        "posted": str(node.get("datePosted", "")),
        "employment_type": ", ".join(node["employmentType"]) if isinstance(node.get("employmentType"), list)
        else str(node.get("employmentType", "")),
        "salary": salary_value,
        "url": node.get("url", ""),
        "emails": find_emails(description),
    }
