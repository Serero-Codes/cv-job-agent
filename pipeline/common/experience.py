"""Find how many years of experience a posting asks for.

Used to keep only roles that ask for 0 to MAX_EXPERIENCE_YEARS (default 2) years.
A number only counts when it sits next to the word "experience", so "2 year contract"
and "3-year degree" are ignored.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_WORD_NUMBERS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}
_YEARS = r"(?:years?|yrs?)"
_NUM = r"(\d{1,2}(?:\.\d)?)"

# Order matters: earlier patterns win when matches overlap.
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("none", re.compile(r"no (?:prior |previous |work )?experience (?:is )?(?:required|necessary|needed)|"
                        r"experience (?:is )?not (?:required|necessary|needed)")),
    ("range", re.compile(_NUM + r"\s*(?:-|–|—|to)\s*" + _NUM + r"\s*\+?\s*" + _YEARS)),
    ("upto", re.compile(r"(?:up to|maximum of|max\.?|not more than|less than)\s*" + _NUM + r"\s*" + _YEARS)),
    ("min", re.compile(r"(?:minimum|min\.?|at least|no less than|more than|over)\s*(?:of\s*)?" + _NUM
                       + r"\s*\+?\s*" + _YEARS)),
    ("plus", re.compile(_NUM + r"\s*\+\s*" + _YEARS)),
    ("plain", re.compile(_NUM + r"\s*" + _YEARS)),
]
_NOT_EXPERIENCE = re.compile(r"^[\s'’-]*(?:\w+\s+){0,2}?(?:degree|diploma|contract|old|programme|program|"
                             r"qualification|course|fixed[- ]term|warranty|period|bachelor)")


@dataclass
class ExperienceReq:
    min_years: float
    max_years: float | None
    snippet: str


def _prepare(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"\b(" + "|".join(_WORD_NUMBERS) + r")\b", lambda m: _WORD_NUMBERS[m.group(1)], t)
    t = re.sub(r"(\d+)\s*\(\s*\d+\s*\)", r"\1", t)  # "two (2) years" -> "2 years"
    return re.sub(r"\s+", " ", t)


def find_requirements(text: str) -> list[ExperienceReq]:
    t = _prepare(text)
    taken: list[tuple[int, int]] = []
    found: list[ExperienceReq] = []
    for kind, pattern in _PATTERNS:
        for m in pattern.finditer(t):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            window = t[max(0, m.start() - 60): m.end() + 80]
            if kind != "none":
                if "experienc" not in window or _NOT_EXPERIENCE.match(t[m.end():m.end() + 40]):
                    continue
            taken.append((m.start(), m.end()))
            snippet = t[max(0, m.start() - 30): m.end() + 30].strip()
            if kind == "none":
                found.append(ExperienceReq(0, 0, snippet))
            elif kind == "range":
                found.append(ExperienceReq(float(m.group(1)), float(m.group(2)), snippet))
            elif kind == "upto":
                found.append(ExperienceReq(0, float(m.group(1)), snippet))
            elif kind in ("min", "plus"):
                found.append(ExperienceReq(float(m.group(1)), None, snippet))
            else:
                n = float(m.group(1))
                found.append(ExperienceReq(n, n, snippet))
    return found


def required_experience(text: str) -> ExperienceReq | None:
    """The strictest requirement in the text (highest minimum), or None if none is stated."""
    reqs = find_requirements(text)
    if not reqs:
        return None
    return max(reqs, key=lambda r: r.min_years)
