"""Queue payload schema shared by scrapers and workers."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

SCHEMA_VERSION = 1


def canonical_url(url: str) -> str:
    """Drop query/fragment (tracking params like ?jobindex=3) so duplicates collapse."""
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


def job_id_for(url: str) -> str:
    return hashlib.sha256(canonical_url(url).encode("utf-8")).hexdigest()[:24]


@dataclass
class JobPosting:
    source: str
    title: str
    url: str
    company: str = ""
    location: str = ""
    description: str = ""
    recipient_email: str = ""
    apply_url: str = ""
    posted: str = ""
    employment_type: str = ""
    salary: str = ""
    region: str = ""
    is_remote: bool = False
    search_keyword: str = ""
    experience_min: float | None = None
    experience_max: float | None = None
    experience_text: str = ""
    scraped_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    schema_version: int = SCHEMA_VERSION

    @property
    def job_id(self) -> str:
        return job_id_for(self.url)

    def to_message(self) -> dict:
        data = asdict(self)
        data["job_id"] = self.job_id
        data["url"] = canonical_url(self.url) if "?" in self.url else self.url
        return data

    @classmethod
    def from_message(cls, data: dict) -> "JobPosting":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})
