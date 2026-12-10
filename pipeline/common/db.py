"""MongoDB access. Uses the same cluster + database as dbAnalytics.js.

Collections
-----------
applications   (existing)  only real drafts/sends are written, in the exact shape
                           dbAnalytics.js expects, so the dashboard counts them.
scraped_jobs   (new)       every accepted posting, unique by job_id (dedupe across runs).
pipeline_jobs  (new)       per-job state: ready_for_review, needs_manual_apply, skipped_low_fit,
                           drafted, submitted, applied_manually, skipped_by_user, failed, ...
career_pages   (new)       company career pages found by web-search discovery.
pipeline_runs  (new)       one document per scraper run (counts, errors, budget used).
job_queue      (new)       only when QUEUE_BACKEND=mongo.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from functools import lru_cache

from pipeline.config import settings

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@lru_cache(maxsize=1)
def get_db():
    if not settings.MONGODB_URI:
        return None
    from pymongo import ASCENDING, DESCENDING, MongoClient

    client = MongoClient(settings.MONGODB_URI, serverSelectionTimeoutMS=8000, appname="cv-pipeline")
    db = client[settings.MONGODB_DB_NAME]
    db.scraped_jobs.create_index("job_id", unique=True)
    db.scraped_jobs.create_index("fingerprint")
    db.scraped_jobs.create_index([("scraped_at", DESCENDING)])
    db.pipeline_jobs.create_index("job_id", unique=True)
    db.career_pages.create_index("url", unique=True)
    db.job_queue.create_index([("status", ASCENDING), ("available_at", ASCENDING)])
    db.job_queue.create_index("job_id", unique=True)
    db.applications.create_index("pipelineJobId", sparse=True)
    return db


def job_fingerprint(title: str, company: str) -> str:
    """Same posting listed under two URLs (boards do this) -> same fingerprint."""
    import hashlib
    import re

    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()  # noqa: E731
    return hashlib.sha256(f"{norm(title)}|{norm(company)}".encode()).hexdigest()[:24]


def is_known_job(job_id: str, fingerprint: str | None = None) -> bool:
    db = get_db()
    if db is None:
        return False
    query = {"$or": [{"job_id": job_id}, {"fingerprint": fingerprint}]} if fingerprint else {"job_id": job_id}
    return bool(db.scraped_jobs.find_one(query, {"_id": 1}))


def save_scraped_job(message: dict) -> bool:
    """Insert if new. Returns True when the job had not been seen before."""
    db = get_db()
    if db is None:
        return True
    from pymongo.errors import DuplicateKeyError

    fp = job_fingerprint(message.get("title", ""), message.get("company", ""))
    if db.scraped_jobs.find_one({"fingerprint": fp}, {"_id": 1}):
        return False  # same title + company already scraped under another URL
    try:
        db.scraped_jobs.insert_one({**message, "fingerprint": fp, "first_seen": utcnow()})
        return True
    except DuplicateKeyError:
        return False


def save_career_page(url: str, meta: dict) -> None:
    db = get_db()
    if db is None:
        return
    db.career_pages.update_one(
        {"url": url},
        {"$set": {**meta, "last_seen": utcnow()}, "$setOnInsert": {"first_seen": utcnow()}},
        upsert=True,
    )


def known_career_pages(limit: int) -> list[dict]:
    db = get_db()
    if db is None:
        return []
    return list(db.career_pages.find({}).sort("last_checked", 1).limit(limit))


def mark_career_page_checked(url: str, jobs_found: int) -> None:
    db = get_db()
    if db is not None:
        db.career_pages.update_one({"url": url}, {"$set": {"last_checked": utcnow(), "last_jobs_found": jobs_found}})


def record_run(summary: dict) -> None:
    db = get_db()
    if db is not None:
        db.pipeline_runs.insert_one({**summary, "finished_at": utcnow()})


def set_pipeline_status(job_id: str, status: str, **fields) -> None:
    db = get_db()
    if db is None:
        log.info("[pipeline_jobs] %s -> %s %s", job_id, status, fields)
        return
    db.pipeline_jobs.update_one(
        {"job_id": job_id},
        {"$set": {"status": status, "updated_at": utcnow(), **fields},
         "$setOnInsert": {"created_at": utcnow()},
         "$push": {"history": {"status": status, "at": utcnow()}}},
        upsert=True,
    )


def pipeline_status(job_id: str) -> str | None:
    db = get_db()
    if db is None:
        return None
    doc = db.pipeline_jobs.find_one({"job_id": job_id}, {"status": 1})
    return doc.get("status") if doc else None


def sends_today() -> int:
    db = get_db()
    if db is None:
        return 0
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.applications.count_documents(
        {"source": "pipeline", "status": "submitted", "createdAt": {"$gte": start}}
    )


def log_application(entry: dict) -> str | None:
    """Mirror of logApplication() in dbAnalytics.js, plus pipeline-only fields.

    Field names/casing match the Node module exactly so /api/analytics picks these up.
    """
    db = get_db()
    if db is None:
        return None
    doc = {
        "roleTitle": entry.get("roleTitle") or "Unknown Role",
        "companyName": entry.get("companyName") or "Unknown Company",
        "recipientEmail": entry.get("recipientEmail") or "",
        "subject": entry.get("subject") or "",
        "selectedCvFile": entry.get("selectedCvFile") or "",
        "matchedKeywords": entry.get("matchedKeywords") or [],
        "draftId": entry.get("draftId") or "",
        "status": entry.get("status", "drafted"),  # dashboard understands drafted | submitted
        "createdAt": utcnow(),
        # pipeline extras (ignored by the existing dashboard)
        "source": "pipeline",
        "jobSource": entry.get("jobSource", ""),
        "jobUrl": entry.get("jobUrl", ""),
        "pipelineJobId": entry.get("pipelineJobId", ""),
        "fitScore": entry.get("fitScore"),
        "gmailMessageId": entry.get("gmailMessageId", ""),
    }
    return str(db.applications.insert_one(doc).inserted_id)


# ---- review page ---------------------------------------------------------------------
def claim_pipeline_job(job_id: str, from_statuses: list[str], to_status: str) -> dict | None:
    """Atomically move a job between states (stops double clicks). Returns the job or None."""
    db = get_db()
    if db is None:
        raise RuntimeError("MONGODB_URI is not set; the review page needs MongoDB")
    from pymongo import ReturnDocument

    return db.pipeline_jobs.find_one_and_update(
        {"job_id": job_id, "status": {"$in": from_statuses}},
        {"$set": {"status": to_status, "updated_at": utcnow()},
         "$push": {"history": {"status": to_status, "at": utcnow()}}},
        return_document=ReturnDocument.AFTER,
    )


def list_pipeline_jobs(statuses: list[str] | None = None, limit: int = 200) -> list[dict]:
    db = get_db()
    if db is None:
        return []
    query = {"status": {"$in": statuses}} if statuses else {}
    docs = db.pipeline_jobs.find(query, {"history": 0, "analysis": 0}).sort(
        [("fitScore", -1), ("updated_at", -1)]).limit(limit)
    return [{**d, "_id": str(d["_id"])} for d in docs]


def pipeline_status_counts() -> dict[str, int]:
    db = get_db()
    if db is None:
        return {}
    return {d["_id"]: d["n"] for d in db.pipeline_jobs.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}


# ---- scrape rotation: each run continues where the last one stopped -----------------
def get_scrape_cursor(source: str) -> int:
    db = get_db()
    if db is None:
        return 0
    doc = db.scrape_state.find_one({"_id": source})
    return int(doc.get("cursor", 0)) if doc else 0


def set_scrape_cursor(source: str, cursor: int) -> None:
    db = get_db()
    if db is not None:
        db.scrape_state.update_one({"_id": source}, {"$set": {"cursor": cursor, "updated_at": utcnow()}},
                                   upsert=True)


def get_pipeline_job(job_id: str) -> dict | None:
    db = get_db()
    if db is None:
        return None
    return db.pipeline_jobs.find_one({"job_id": job_id}, {"history": 0})
