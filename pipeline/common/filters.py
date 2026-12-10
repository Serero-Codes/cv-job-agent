"""Seniority, role and location filters applied to every scraped posting."""
from __future__ import annotations

import re

from pipeline.common.experience import ExperienceReq, required_experience
from pipeline.config import settings, targets


def _norm(text: str) -> str:
    collapsed = re.sub(r"\s+", " ", (text or "").lower())
    return " " + collapsed + " "


def _has_word(text: str, term: str) -> bool:
    """Whole-word match so 'intern' doesn't hit 'internal', 'lead' doesn't hit 'leader'."""
    term = term.strip()
    if not term:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None


def seniority_class(title: str) -> str:
    """'senior' (excluded word), 'junior' (junior/graduate/intern word) or 'neutral' (neither)."""
    t = _norm(title)
    if any(_has_word(t, term) for term in targets.SENIORITY_EXCLUDE):
        return "senior"
    if any(_has_word(t, term) for term in targets.SENIORITY_INCLUDE):
        return "junior"
    return "neutral"


def is_junior(title: str) -> bool:
    return seniority_class(title) == "junior"


def is_relevant_role(title: str) -> bool:
    if not settings.REQUIRE_ROLE_MATCH:
        return True
    t = _norm(title)
    return any(_has_word(t, term) for term in targets.ROLE_KEYWORDS)


def is_remote(*texts: str) -> bool:
    t = _norm(" ".join(texts))
    return any(_has_word(t, m) for m in targets.REMOTE_MARKERS)


def match_region(location: str) -> str | None:
    """Return the region key whose aliases appear in the location text."""
    t = _norm(location)
    for key, region in targets.REGIONS.items():
        if any(_has_word(t, alias) for alias in region["aliases"]):
            return key
    return None


def accept(title: str, location: str, extra: str = "") -> tuple[bool, str, str]:
    """Card-level check: (accepted, region_key_or_reason, remote_flag_str).

    Titles with no seniority word ("Software Developer") pass here when
    ALLOW_UNLABELLED_TITLES is on; experience_check() then decides from the description.
    """
    level = seniority_class(title)
    if level == "senior" or (level == "neutral" and not settings.ALLOW_UNLABELLED_TITLES):
        return False, "seniority", ""
    if not is_relevant_role(title):
        return False, "role", ""
    region = match_region(location)
    remote = is_remote(location, extra)
    if region:
        return True, region, "remote" if remote else ""
    if remote and settings.ALLOW_REMOTE:
        return True, "remote", "remote"
    if not location.strip() and settings.ALLOW_UNSPECIFIED_LOCATION:
        return True, "unspecified", ""
    return False, "location", ""


def experience_check(title: str, text: str) -> tuple[bool, str, ExperienceReq | None]:
    """Keep roles asking for 0..MAX_EXPERIENCE_YEARS years.

    Stated requirement -> accept when its minimum is within the limit.
    Nothing stated     -> accept only titles that say junior/graduate/intern.
    """
    req = required_experience(text)
    if req is not None:
        if req.min_years <= settings.MAX_EXPERIENCE_YEARS:
            return True, "ok", req
        return False, "experience", req
    if is_junior(title):
        return True, "ok", None
    return False, "experience_unknown", None
