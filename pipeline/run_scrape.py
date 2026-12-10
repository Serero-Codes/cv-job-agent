"""Scraper entry point (CLI + importable for the scrape Lambda).

Examples
--------
  # Phase 2 parser check: 1 job from CareerJunction, print it, touch nothing else
  python -m pipeline.run_scrape --source careerjunction --limit 1 --queue stdout --no-db

  # All boards, max 2 jobs total, push to the configured queue (mongo/sqs)
  python -m pipeline.run_scrape --limit 2

  # Discover company career pages via web search, then scrape them
  python -m pipeline.run_scrape --source career_pages --discover --limit 2
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone

from pipeline.common import db
from pipeline.common.http_client import BudgetExceeded, PoliteSession, SourceBudgetExceeded
from pipeline.config import settings
from pipeline.messaging import get_queue
from pipeline.scrapers import SCRAPERS
from pipeline.scrapers.career_pages import CareerPageDiscovery, CareerPageScraper

log = logging.getLogger("pipeline.run_scrape")
ALL_SOURCES = list(SCRAPERS) + ["career_pages"]


def run(sources: list[str], limit: int, queue_backend: str | None = None, discover: bool = False,
        use_db: bool = True, enqueue: bool = True, progress=None) -> dict:
    """progress: optional callable(message) for live status (the review page uses it)."""
    say = progress or (lambda _msg: None)
    names = {"careerjunction": "CareerJunction", "careers24": "Careers24", "pnet": "Pnet",
             "career_pages": "company career pages"}
    started = time.time()
    if not use_db:
        db.get_db.cache_clear()
        settings.MONGODB_URI = ""  # in-process only: disables all Mongo reads/writes
    session = PoliteSession()
    queue = get_queue(queue_backend) if enqueue else None
    summary = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "sources": {}, "enqueued": 0, "limit": limit, "proxies": len(session.proxies),
    }
    remaining = limit
    try:
        for source in sources:
            if remaining <= 0:
                break
            per_source = min(remaining, settings.MAX_JOBS_PER_SOURCE)
            session.start_source(settings.MAX_REQUESTS_PER_SOURCE)
            say(f"Searching {names.get(source, source)}… ({summary['enqueued']} new so far)")
            scraper = None
            try:
                if source == "career_pages":
                    pages = []
                    if discover:
                        pages = CareerPageDiscovery(session).discover(settings.MAX_SEARCH_QUERIES_PER_RUN)
                    pages = (pages + db.known_career_pages(settings.MAX_CAREER_PAGES_PER_RUN))[
                        : settings.MAX_CAREER_PAGES_PER_RUN]
                    scraper = CareerPageScraper(session)
                    jobs = scraper.run(pages, per_source)
                else:
                    scraper = SCRAPERS[source](session)
                    jobs = scraper.run(per_source)

                for job in jobs:
                    message = job.to_message()
                    is_new = db.save_scraped_job(message)
                    if not is_new:
                        continue
                    if queue is not None and queue.publish(message):
                        summary["enqueued"] += 1
                        db.set_pipeline_status(
                            job.job_id, "queued", source=job.source, title=job.title, company=job.company,
                            url=job.url, applyUrl=job.apply_url or job.url, location=job.location,
                            region=job.region, posted=job.posted, salary=job.salary,
                            experienceMin=job.experience_min, experienceText=job.experience_text,
                            description=(job.description or "")[:4000], foundAt=summary["started_at"])
                        say(f"Searching {names.get(source, source)}… ({summary['enqueued']} new so far)")
                    remaining -= 1
                    log.info("[%s] accepted: %s @ %s (%s)", source, job.title, job.company, job.location)
            except SourceBudgetExceeded as exc:
                log.info("[%s] %s; moving to the next source", source, exc)
                if scraper is not None:
                    scraper.stats.setdefault("errors", []).append(str(exc))
            finally:
                if scraper is not None:
                    stats = dict(scraper.stats)
                    stats["requests"] = session.source_requests
                    summary["sources"][source] = stats
    except BudgetExceeded as exc:
        log.warning("Stopping run: %s", exc)
        summary["budget_exhausted"] = True
    summary["requests_made"] = session.requests_made
    summary["duration_s"] = round(time.time() - started, 1)
    db.record_run(summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--source", action="append", choices=ALL_SOURCES,
                   help="repeatable; default = all boards (career_pages only with --discover or known pages)")
    p.add_argument("--limit", type=int, default=settings.MAX_JOBS_PER_RUN, help="max jobs this run (default %(default)s)")
    p.add_argument("--queue", choices=["mongo", "sqs", "stdout"], default=None)
    p.add_argument("--discover", action="store_true", help="run web-search discovery for career pages")
    p.add_argument("--no-db", action="store_true", help="don't read/write MongoDB (pure parser test)")
    p.add_argument("--no-enqueue", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sources = args.source or list(SCRAPERS)
    summary = run(sources, args.limit, args.queue, args.discover, use_db=not args.no_db,
                  enqueue=not args.no_enqueue)
    print(json.dumps(summary, indent=2, default=str), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
