"""Message-queue abstraction. Backends: mongo (local/dev), sqs (AWS serverless), stdout (debug)."""
from __future__ import annotations

from pipeline.config import settings
from pipeline.messaging.base import JobQueue, QueueMessage


def get_queue(backend: str | None = None) -> JobQueue:
    backend = (backend or settings.QUEUE_BACKEND).lower()
    if backend == "sqs":
        from pipeline.messaging.sqs_queue import SQSQueue

        return SQSQueue()
    if backend == "mongo":
        from pipeline.messaging.mongo_queue import MongoQueue

        return MongoQueue()
    if backend == "stdout":
        from pipeline.messaging.base import StdoutQueue

        return StdoutQueue()
    raise ValueError(f"Unknown QUEUE_BACKEND: {backend}")


__all__ = ["get_queue", "JobQueue", "QueueMessage"]
