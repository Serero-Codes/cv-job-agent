"""Shared scraping loop: search -> parse cards -> filter -> dedupe -> enrich -> yield."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Iterator

from bs4 import BeautifulSoup

from pipeline.common import db, filters
from pipeline.common.extract import find_emails, job_postings_from_jsonld
from pipeline.common.http_client import (
    BudgetExceeded,
    DisallowedByRobots,
    HostBlocked,
    PoliteSession,
)
from pipeline.common.models import JobPosting
from pipeline.config import settings, targets

log = logging.getLogger(__name__)


class BaseScraper(ABC):
    name: str = "base"
    base_url: str = ""
    supports_detail_pages: bool = True
    description_selector: str = ".v-descrip, .job-details-description, .job-description, #job-description, article, main"

    def __init__(self, session: PoliteSession | None = None, *, skip_known: bool = True):
        self.session = session or PoliteSession()
        self.skip_known = skip_known
        self.stats = {"pages": 0, "cards": 0, "rejected": {}, "accepted": 0, "duplicates": 0, "errors": []}

    # ---- to implement per board ----------------------------------------------------
    @abstractmethod
    def search_urls(self) -> Iterator[tuple[str, str, str]]:
        """Yield (url, keyword, region_key) in priority order."""

    @abstractmethod
    def parse_listing(self, html: str) -> list[JobPosting]:
        """Pure function: search-results HTML -> postings (unfiltered)."""

    # ---- shared behaviour ------------------------------------------------------------
    def enrich(self, job: JobPosting) -> JobPosting:
        """Fetch the detail page and merge schema.org JobPosting data + contact email."""
        if not (settings.FETCH_DETAIL_PAGES and self.supports_detail_pages):
            return job
        try:
            resp = self.session.get(job.url, referer=self.base_url)
        except (HostBlocked, DisallowedByRobots) as exc:
            log.info("[%s] detail skipped for %s: %s", self.name, job.url, exc)
            return job
        soup = BeautifulSoup(resp.content, "html.parser")
        ld = job_postings_from_jsonld(soup)
        if ld:
            d = ld[0]
            job.description = d["description"] or job.description
            job.company = job.company or d["company"]
            job.location = job.location or d["location"]
            job.posted = job.posted or d["posted"]
            job.employment_type = job.employment_type or d["employment_type"]
            job.salary = job.salary or d["salary"]
        # Some boards (Careers24) put only a teaser in JSON-LD; prefer the full on-page text
        main = soup.select_one(self.description_selector)
        if main:
            page_text = main.get_text("\n", strip=True)[:8000]
            if len(page_text) > len(job.description):
                job.description = page_text
        emails = find_emails(job.description) or find_emails(soup.get_text(" "))
        if emails and not job.recipient_email:
            job.recipient_email = emails[0]
        return job

    def _reject(self, reason: str) -> None:
        self.stats["rejected"][reason] = self.stats["rejected"].get(reason, 0) + 1

    def run(self, limit: int | None = None) -> Iterator[JobPosting]:
        limit = limit or settings.MAX_JOBS_PER_SOURCE
        seen: set[str] = set()
        produced = 0
        unlabelled_checks = 0
        # Rotate: start where the previous run stopped, so repeat runs search new pages
        urls = list(self.search_urls())
        start = db.get_scrape_cursor(self.name) % len(urls) if urls else 0
        ordered = urls[start:] + urls[:start]
        for offset, (url, keyword, region) in enumerate(ordered):
            if produced >= limit:
                return
            db.set_scrape_cursor(self.name, (start + offset + 1) % len(urls))
            try:
                resp = self.session.get(url, referer=self.base_url)
            except DisallowedByRobots:
                log.warning("[%s] robots.txt disallows %s", self.name, url)
                self.stats["errors"].append(f"robots:{url}")
                continue
            except HostBlocked as exc:
                log.warning("[%s] blocked: %s", self.name, exc)
                self.stats["errors"].append(f"blocked:{exc}")
                return
            except BudgetExceeded:
                raise
            if resp.status_code != 200:
                self.stats["errors"].append(f"http{resp.status_code}:{url}")
                continue
            self.stats["pages"] += 1
            cards = self.parse_listing(resp.text)
            # Junior/graduate/intern titles first: they rarely need a detail page to qualify
            cards.sort(key=lambda j: filters.seniority_class(j.title) != "junior")
            self.stats["cards"] += len(cards)
            log.info("[%s] %s cards from %s", self.name, len(cards), url)
            for job in cards:
                if produced >= limit:
                    return
                if job.job_id in seen:
                    continue
                seen.add(job.job_id)
                ok, region_or_reason, remote = filters.accept(job.title, job.location)
                if not ok:
                    self._reject(region_or_reason)
                    continue
                if self.skip_known and db.is_known_job(job.job_id, db.job_fingerprint(job.title, job.company)):
                    self.stats["duplicates"] += 1
                    continue
                job.region = region_or_reason
                job.is_remote = bool(remote)
                job.search_keyword = keyword
                if filters.seniority_class(job.title) == "neutral":
                    # "Software Developer": only worth a detail fetch if the card hints at 0-2 years,
                    # or while we still have checks left for this source
                    hinted = filters.experience_check(job.title, job.description)[0]
                    if not hinted and not self.supports_detail_pages:
                        self._reject("experience_unknown")
                        continue
                    if not hinted:
                        if unlabelled_checks >= settings.MAX_UNLABELLED_CHECKS_PER_SOURCE:
                            self._reject("unlabelled_cap")
                            continue
                        unlabelled_checks += 1
                try:
                    job = self.enrich(job)
                except BudgetExceeded:
                    pass  # keep the card-level data we already have
                if not apply_experience_filter(job):
                    self._reject("experience")
                    continue
                produced += 1
                self.stats["accepted"] += 1
                yield job

    @staticmethod
    def region_slugs() -> list[tuple[str, str]]:
        return [(key, r["slug"]) for key, r in targets.REGIONS.items()]


def apply_experience_filter(job: JobPosting) -> bool:
    """0..MAX_EXPERIENCE_YEARS check on title + description; records what was found on the job."""
    ok, _reason, req = filters.experience_check(job.title, f"{job.title}\n{job.description}")
    if req is not None:
        job.experience_min, job.experience_max, job.experience_text = req.min_years, req.max_years, req.snippet
    return ok
