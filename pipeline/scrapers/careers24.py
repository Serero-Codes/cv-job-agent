"""Careers24 (careers24.com).

URL format: /jobs/lc-<location>/kw-<keywords>/  (location slug before keyword slug;
the reverse order silently drops the location filter). Detail pages carry schema.org
JobPosting JSON-LD and frequently a recruiter email address.
"""
from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from pipeline.common.models import JobPosting
from pipeline.config import targets
from pipeline.scrapers.base import BaseScraper

# Careers24 location slugs (province for Gauteng/KZN, city where it is recognised)
_C24_LOCATIONS = {
    "gauteng": ["gauteng"],
    "durban": ["kwazulu-natal"],
    "east-london": ["eastern-cape"],
    "george": ["western-cape"],
    "port-elizabeth": ["eastern-cape"],
}


class Careers24Scraper(BaseScraper):
    name = "careers24"
    base_url = "https://www.careers24.com/"

    def search_urls(self) -> Iterator[tuple[str, str, str]]:
        emitted: set[str] = set()
        for keyword in targets.SEARCH_KEYWORDS:
            for region, slugs in _C24_LOCATIONS.items():
                for slug in slugs:
                    url = f"https://www.careers24.com/jobs/lc-{slug}/kw-{quote(keyword)}/"
                    if url in emitted:  # EC covers both East London and PE
                        continue
                    emitted.add(url)
                    yield url, keyword, region

    def parse_listing(self, html: str) -> list[JobPosting]:
        soup = BeautifulSoup(html, "html.parser")
        jobs = []
        for card in soup.select('div.job-card[data-control="job-card"], div.job-card'):
            title_a = card.select_one('a[data-control="vacancy-title"][href], .job-card-head a[href]')
            if not title_a:
                continue
            left = [li.get_text(" ", strip=True) for li in card.select(".job-card-left li")]
            location = left[0] if left else ""
            job_type = next((x.replace("Job Type:", "").strip() for x in left if x.startswith("Job Type")), "")
            posted_line = next((x for x in left if x.startswith("Posted")), "")
            posted_match = re.search(r"\d{1,2} \w{3,9} \d{4}", posted_line)
            posted = posted_match.group(0) if posted_match else ""
            company_img = card.select_one(".job-card-right img[alt]")
            jobs.append(
                JobPosting(
                    source=self.name,
                    title=title_a.get_text(" ", strip=True),
                    url=urljoin(self.base_url, title_a["href"]),
                    company=company_img["alt"] if company_img else "",
                    location=location,
                    employment_type=job_type,
                    posted=posted,
                    is_remote="remote" in location.lower(),
                )
            )
        return jobs
