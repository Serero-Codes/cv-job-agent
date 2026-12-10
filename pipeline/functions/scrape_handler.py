"""AWS Lambda: scheduled scraper -> SQS.

EventBridge schedule input (all optional):
  {"sources": ["careerjunction", "careers24"], "limit": 2, "discover": false}
"""
from __future__ import annotations

import logging

from pipeline.config import settings
from pipeline.run_scrape import run
from pipeline.scrapers import SCRAPERS

logging.getLogger().setLevel(logging.INFO)


def handler(event, context):  # noqa: ARG001 - Lambda signature
    event = event or {}
    summary = run(
        sources=event.get("sources") or list(SCRAPERS),
        limit=int(event.get("limit") or settings.MAX_JOBS_PER_RUN),
        queue_backend=event.get("queue") or settings.QUEUE_BACKEND,
        discover=bool(event.get("discover", False)),
    )
    return {"enqueued": summary["enqueued"], "requests": summary["requests_made"],
            "sources": {k: v.get("accepted", 0) for k, v in summary["sources"].items()}}
