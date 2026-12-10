"""Your details for filling application forms on job sites.

Defaults match the signature the pipeline already puts in every email. Override any of them in
.env (APPLICANT_FIRST_NAME, APPLICANT_PHONE, ...).
"""
from __future__ import annotations

from pipeline.config import settings

_DEFAULTS = {
    "first_name": "Serero",
    "middle_name": "Immanuel",
    "last_name": "Mokwena",
    "email": "sereroemmanuel4@gmail.com",
    "phone": "+27 76 533 4475",
    "city": "Johannesburg",
    "province": "Gauteng",
    "country": "South Africa",
    "linkedin": "https://www.linkedin.com/in/serero-mokwena",
    "github": "https://github.com/Serero-Codes",
    "website": "https://github.com/Serero-Codes",
    "highest_qualification": "National Diploma in Information Technology (Software Development)",
    "notice_period": "Immediately available",
}


def applicant() -> dict:
    data = {k: settings.current(f"APPLICANT_{k.upper()}") or v for k, v in _DEFAULTS.items()}
    data["full_name"] = " ".join(p for p in (data["first_name"], data["middle_name"], data["last_name"]) if p)
    data["location"] = f'{data["city"]}, {data["province"]}'
    return data
