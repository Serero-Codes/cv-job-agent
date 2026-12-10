"""CareerJunction (careerjunction.co.za).

Its search ignores the `location` query parameter, so we put the city into the
keyword string and rely on the location filter after parsing. robots.txt: Allow /.
"""
from __future__ import annotations

from typing import Iterator
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from pipeline.common.models import JobPosting
from pipeline.config import targets
from pipeline.scrapers.base import BaseScraper

# CareerJunction matches cities better than provinces in free-text search
# CareerJunction ignores its location filter, and adding a city to the keywords shrinks results to
# 1-3 per page. One nationwide search per keyword (50 per page) finds far more; the location
# post-filter then keeps only Gauteng / Durban / East London / George / Port Elizabeth jobs.
_CJ_EXTRA_KEYWORDS = ["junior software", "junior data", "junior cloud", "junior IT support",
                      "graduate programme", "internship IT", "learnership IT"]


class CareerJunctionScraper(BaseScraper):
    name = "careerjunction"
    base_url = "https://www.careerjunction.co.za/"

    def search_urls(self) -> Iterator[tuple[str, str, str]]:
        seen = set()
        for keyword in [*targets.SEARCH_KEYWORDS, *_CJ_EXTRA_KEYWORDS]:
            if keyword.lower() in seen:
                continue
            seen.add(keyword.lower())
            yield (
                f"https://www.careerjunction.co.za/jobs/results?keywords={quote_plus(keyword)}&PerPage=50",
                keyword,
                "",
            )

    def parse_listing(self, html: str) -> list[JobPosting]:
        soup = BeautifulSoup(html, "html.parser")
        jobs = []
        for card in soup.select("div.job-result"):
            title_a = card.select_one(".job-result-title h2 a[href]")
            if not title_a:
                continue
            company = card.select_one(".job-result-title h3")
            location = card.select_one("li.location")
            position = card.select_one("li.position")
            salary = card.select_one("li.salary")
            posted = card.select_one("li.updated-time")
            jobs.append(
                JobPosting(
                    source=self.name,
                    title=title_a.get_text(" ", strip=True),
                    url=urljoin(self.base_url, title_a["href"]),
                    company=company.get_text(" ", strip=True) if company else "",
                    location=location.get_text(" ", strip=True) if location else "",
                    employment_type=position.get_text(" ", strip=True) if position else "",
                    salary=salary.get_text(" ", strip=True) if salary else "",
                    posted=posted.get_text(" ", strip=True).replace("Posted ", "") if posted else "",
                )
            )
        return jobs
