"""MongoDB-backed queue with visibility timeouts + dead-lettering.

Zero new infrastructure: reuses MONGODB_URI. Good for local runs and a single
worker; switch to SQS for real serverless fan-out.
"""
from __future__ import annotations

from datetime import timedelta

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from pipeline.common.db import get_db, utcnow
from pipeline.config import settings
from pipeline.messaging.base import JobQueue, QueueMessage


class MongoQueue(JobQueue):
    def __init__(self):
        db = get_db()
        if db is None:
            raise RuntimeError("QUEUE_BACKEND=mongo requires MONGODB_URI")
        self.col = db.job_queue

    def publish(self, payload: dict) -> str | None:
        try:
            res = self.col.insert_one({
                "job_id": payload["job_id"],
                "body": payload,
                "status": "pending",
                "attempts": 0,
                "available_at": utcnow(),
                "created_at": utcnow(),
            })
            return str(res.inserted_id)
        except DuplicateKeyError:
            return None

    def receive(self, max_messages: int = 1) -> list[QueueMessage]:
        out = []
        for _ in range(max_messages):
            now = utcnow()
            doc = self.col.find_one_and_update(
                {"status": {"$in": ["pending", "processing"]}, "available_at": {"$lte": now}},
                {"$set": {"status": "processing",
                          "available_at": now + timedelta(seconds=settings.QUEUE_VISIBILITY_SECONDS)},
                 "$inc": {"attempts": 1}},
                sort=[("available_at", 1)],
                return_document=ReturnDocument.AFTER,
            )
            if not doc:
                break
            if doc["attempts"] > settings.QUEUE_MAX_ATTEMPTS:
                self.col.update_one({"_id": doc["_id"]}, {"$set": {"status": "dead"}})
                continue
            out.append(QueueMessage(body=doc["body"], receipt=str(doc["_id"]), attempts=doc["attempts"]))
        return out

    def ack(self, message: QueueMessage) -> None:
        from bson import ObjectId

        self.col.update_one({"_id": ObjectId(message.receipt)},
                            {"$set": {"status": "done", "done_at": utcnow()}})

    def release(self, message: QueueMessage, error: str) -> None:
        from bson import ObjectId

        self.col.update_one(
            {"_id": ObjectId(message.receipt)},
            {"$set": {"status": "pending", "available_at": utcnow(), "last_error": error[:2000]},
             "$inc": {"attempts": -1}},
        )

    def nack(self, message: QueueMessage, error: str) -> None:
        from bson import ObjectId

        dead = message.attempts >= settings.QUEUE_MAX_ATTEMPTS
        backoff = timedelta(seconds=60 * (2 ** message.attempts))
        self.col.update_one(
            {"_id": ObjectId(message.receipt)},
            {"$set": {"status": "dead" if dead else "pending",
                      "available_at": utcnow() + backoff,
                      "last_error": error[:2000]}},
        )
