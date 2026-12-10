"""General web-search loop that discovers company career pages in the target cities,
then extracts junior/graduate/intern postings from them.

Discovery providers
-------------------
google_cse  Google Programmable Search JSON API (100 free queries/day). Recommended:
            it is an official API, so no scraping of Google results pages.
duckduckgo  html.duckduckgo.com fallback when no CSE key is configured. Use sparingly.

Extraction order per career page
--------------------------------
1. Hosted ATS with public JSON feeds (Greenhouse, Lever, SmartRecruiters).
2. schema.org JobPosting JSON-LD embedded in the page.
3. Heuristic: anchors whose text passes the seniority + role filters.
"""
from __future__ import annotations

import logging
import random
import re
from typing import Iterator
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from pipeline.common import db, filters
from pipeline.common.extract import clean_text, find_emails, job_postings_from_jsonld
from pipeline.common.http_client import BudgetExceeded, DisallowedByRobots, HostBlocked, PoliteSession
from pipeline.common.models import JobPosting
from pipeline.config import settings, targets
from pipeline.scrapers.base import apply_experience_filter

log = logging.getLogger(__name__)

CAREER_URL_HINTS = re.compile(
    r"career|vacanc|jobs?\b|join-?us|work-with-us|opportunit|graduate|internship|recruit|talent|"
    r"greenhouse\.io|lever\.co|smartrecruiters|myworkdayjobs|successfactors|bamboohr|zohorecruit|"
    r"workable\.com|recruitee|teamtailor|pnet\.co\.za/cmp",
    re.I,
)


# ---------------------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------------------
class CareerPageDiscovery:
    def __init__(self, session: PoliteSession):
        self.session = session

    def queries(self) -> Iterator[tuple[str, str]]:
        # Shuffled so that many small (Phase 2) runs eventually cover every city x template
        combos = [(t.format(city=c), c) for t in targets.DISCOVERY_QUERY_TEMPLATES
                  for c in targets.DISCOVERY_CITIES]
        random.shuffle(combos)
        yield from combos

    @staticmethod
    def _google_cse(query: str) -> list[str]:
        # Official API with key auth: call directly, no proxies or header rotation needed.
        r = requests.get(
            "https://www.googleapis.com/customsearch/v1",
            params={"key": settings.GOOGLE_CSE_KEY, "cx": settings.GOOGLE_CSE_CX, "q": query,
                    "num": 10, "gl": "za", "cr": "countryZA"},
            timeout=settings.REQUEST_TIMEOUT,
        )
        r.raise_for_status()
        return [item["link"] for item in r.json().get("items", [])]

    def _duckduckgo(self, query: str) -> list[str]:
        resp = self.session.get(
            "https://html.duckduckgo.com/html/?q=" + quote_plus(query) + "&kl=za-en",
            referer="https://duckduckgo.com/",
        )
        soup = BeautifulSoup(resp.text, "html.parser")
        links = []
        for a in soup.select("a.result__a[href]"):
            href = a["href"]
            if "uddg=" in href:  # DDG redirect wrapper
                href = unquote(parse_qs(urlsplit(href).query).get("uddg", [href])[0])
            links.append(href)
        return links

    def search(self, query: str) -> list[str]:
        if settings.SEARCH_PROVIDER == "google_cse" and settings.GOOGLE_CSE_KEY and settings.GOOGLE_CSE_CX:
            return self._google_cse(query)
        return self._duckduckgo(query)

    @staticmethod
    def looks_like_career_page(url: str) -> bool:
        host = urlsplit(url).netloc.lower()
        if any(host == d or host.endswith("." + d) for d in targets.AGGREGATOR_DOMAINS):
            return False
        return bool(CAREER_URL_HINTS.search(url))

    def discover(self, max_queries: int) -> list[dict]:
        found: list[dict] = []
        for i, (query, city) in enumerate(self.queries()):
            if i >= max_queries:
                break
            try:
                results = self.search(query)
            except (HostBlocked, DisallowedByRobots, BudgetExceeded) as exc:
                log.warning("Discovery search stopped: %s", exc)
                break
            except Exception as exc:  # noqa: BLE001 - API quota / network
                log.warning("Discovery query failed (%s): %s", query, exc)
                continue
            for url in results:
                if not self.looks_like_career_page(url):
                    continue
                url = normalise_ats_url(url)
                if any(f["url"] == url for f in found):
                    continue
                meta = {"city": city, "query": query, "domain": urlsplit(url).netloc}
                db.save_career_page(url, meta)
                found.append({"url": url, **meta})
        return found


def normalise_ats_url(url: str) -> str:
    """Collapse individual ATS job links to the company's board root (one feed per company)."""
    for ats, pattern in targets.ATS_PATTERNS.items():
        m = re.search(pattern, url)
        if m:
            host = {"greenhouse": "boards.greenhouse.io", "lever": "jobs.lever.co",
                    "smartrecruiters": "careers.smartrecruiters.com"}[ats]
            return f"https://{host}/{m.group(1)}"
    return url


# ---------------------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------------------
class CareerPageScraper:
    name = "career_page"

    def __init__(self, session: PoliteSession | None = None, *, skip_known: bool = True):
        self.session = session or PoliteSession()
        self.skip_known = skip_known
        self.stats = {"pages": 0, "accepted": 0, "rejected": {}, "errors": []}

    # ---- ATS feeds -------------------------------------------------------------------
    def _ats_jobs(self, url: str) -> list[JobPosting] | None:
        for ats, pattern in targets.ATS_PATTERNS.items():
            m = re.search(pattern, url)
            if not m:
                continue
            token = m.group(1)
            try:
                if ats == "greenhouse":
                    data = self.session.get(
                        f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true",
                        headers={"Accept": "application/json"}).json()
                    return [JobPosting(source=f"ats:{ats}", title=j["title"], url=j["absolute_url"],
                                       company=token, location=(j.get("location") or {}).get("name", ""),
                                       description=clean_text(j.get("content", "")))
                            for j in data.get("jobs", [])]
                if ats == "lever":
                    data = self.session.get(f"https://api.lever.co/v0/postings/{token}?mode=json",
                                            headers={"Accept": "application/json"}).json()
                    return [JobPosting(source=f"ats:{ats}", title=j["text"], url=j["hostedUrl"],
                                       company=token, location=(j.get("categories") or {}).get("location", ""),
                                       description=clean_text(j.get("descriptionPlain") or j.get("description", "")),
                                       apply_url=j.get("applyUrl", ""))
                            for j in data]
                if ats == "smartrecruiters":
                    data = self.session.get(
                        f"https://api.smartrecruiters.com/v1/companies/{token}/postings?country=za",
                        headers={"Accept": "application/json"}).json()
                    return [JobPosting(source=f"ats:{ats}", title=j["name"],
                                       url=f"https://jobs.smartrecruiters.com/{token}/{j['id']}",
                                       company=(j.get("company") or {}).get("name", token),
                                       location=(j.get("location") or {}).get("city", ""))
                            for j in data.get("content", [])]
            except (ValueError, KeyError) as exc:
                log.info("ATS feed parse failed for %s: %s", url, exc)
                return []
        return None

    # ---- HTML page -------------------------------------------------------------------
    def parse_page(self, html: str, page_url: str, company_hint: str = "") -> list[JobPosting]:
        soup = BeautifulSoup(html, "html.parser")
        company = company_hint or (soup.title.get_text(strip=True).split("|")[0].split("-")[0].strip()
                                   if soup.title else urlsplit(page_url).netloc)
        jobs = [
            JobPosting(source=self.name, title=d["title"], url=d["url"] or page_url,
                       company=d["company"] or company, location=d["location"],
                       description=d["description"], posted=d["posted"],
                       employment_type=d["employment_type"],
                       recipient_email=(d["emails"] or [""])[0])
            for d in job_postings_from_jsonld(soup)
        ]
        if jobs:
            return jobs
        page_emails = find_emails(soup.get_text(" "))
        page_text_location = soup.get_text(" ")[:20000]
        for a in soup.find_all("a", href=True):
            text = a.get_text(" ", strip=True)
            if not (8 <= len(text) <= 140) or not filters.is_junior(text):
                continue
            # Location usually sits in the same card/row as the link
            container = a.find_parent(["li", "tr", "article", "div"]) or a
            loc_text = container.get_text(" ", strip=True)
            if not filters.match_region(loc_text):
                loc_text = page_text_location  # fall back to the page as a whole
            jobs.append(JobPosting(source=self.name, title=text, url=urljoin(page_url, a["href"]),
                                   company=company, location=_short_location(loc_text),
                                   recipient_email=page_emails[0] if page_emails else ""))
        return jobs

    def scrape(self, page_url: str, company_hint: str = "") -> list[JobPosting]:
        jobs = self._ats_jobs(page_url)
        if jobs is None:
            resp = self.session.get(page_url)
            self.stats["pages"] += 1
            jobs = self.parse_page(resp.text, page_url, company_hint)
        return jobs

    def run(self, pages: list[dict], limit: int) -> Iterator[JobPosting]:
        produced = 0
        for page in pages:
            if produced >= limit:
                return
            url = page["url"]
            try:
                jobs = self.scrape(url, page.get("company", ""))
            except (HostBlocked, DisallowedByRobots) as exc:
                self.stats["errors"].append(f"{type(exc).__name__}:{url}")
                continue
            except BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 - arbitrary third-party HTML
                self.stats["errors"].append(f"error:{url}:{exc}")
                continue
            accepted_here = 0
            for job in jobs:
                if produced >= limit:
                    break
                ok, region, remote = filters.accept(job.title, job.location, job.description[:500])
                if not ok:
                    self.stats["rejected"][region] = self.stats["rejected"].get(region, 0) + 1
                    continue
                if self.skip_known and db.is_known_job(job.job_id, db.job_fingerprint(job.title, job.company)):
                    continue
                if not apply_experience_filter(job):
                    self.stats["rejected"]["experience"] = self.stats["rejected"].get("experience", 0) + 1
                    continue
                job.region, job.is_remote = region, bool(remote)
                produced += 1
                accepted_here += 1
                self.stats["accepted"] += 1
                yield job
            db.mark_career_page_checked(url, accepted_here)


def _short_location(text: str) -> str:
    region = filters.match_region(text)
    if not region:
        return ""
    for alias in targets.REGIONS[region]["aliases"]:
        if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", text.lower()):
            return alias.title()
    return region.title()
