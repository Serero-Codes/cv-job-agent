"""Pnet (pnet.co.za, StepStone platform).

* Search URLs are path-based (/jobs/<keyword-slug>/in-<location>) which robots.txt allows;
  query-string search URLs are disallowed, so we never use them.
* Job detail pages sit behind bot protection that resets connections, so by default we
  keep the card-level data only (supports_detail_pages = False). The apply worker treats
  Pnet jobs without an email as "needs_manual_apply".
"""
from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from pipeline.common.models import JobPosting
from pipeline.config import targets
from pipeline.scrapers.base import BaseScraper


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class PnetScraper(BaseScraper):
    name = "pnet"
    base_url = "https://www.pnet.co.za/"
    supports_detail_pages = False

    def search_urls(self) -> Iterator[tuple[str, str, str]]:
        for keyword in targets.SEARCH_KEYWORDS:
            for region, slug in self.region_slugs():
                yield f"https://www.pnet.co.za/jobs/{_slug(keyword)}/in-{slug}", keyword, region

    def parse_listing(self, html: str) -> list[JobPosting]:
        soup = BeautifulSoup(html, "html.parser")
        jobs = []
        for card in soup.select('article[data-at="job-item"]'):
            title_a = card.select_one('a[data-at="job-item-title"][href]')
            if not title_a:
                continue

            def txt(sel: str) -> str:
                el = card.select_one(sel)
                return el.get_text(" ", strip=True) if el else ""

            jobs.append(
                JobPosting(
                    source=self.name,
                    title=title_a.get_text(" ", strip=True),
                    url=urljoin(self.base_url, title_a["href"]),
                    company=txt('[data-at="job-item-company-name"]'),
                    location=txt('[data-at="job-item-location"]'),
                    posted=txt('[data-at="job-item-timeago"]'),
                    description=txt('[data-at="jobcard-content"]'),
                )
            )
        return jobs
