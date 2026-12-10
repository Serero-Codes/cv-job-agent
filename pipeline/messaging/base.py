from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class QueueMessage:
    body: dict
    receipt: str  # backend-specific handle used to ack/nack
    attempts: int = 1


class JobQueue(ABC):
    @abstractmethod
    def publish(self, payload: dict) -> str | None:
        """Enqueue a job payload. Returns a message id (None if de-duplicated)."""

    @abstractmethod
    def receive(self, max_messages: int = 1) -> list[QueueMessage]:
        """Claim up to N messages (they become invisible until acked or timed out)."""

    @abstractmethod
    def ack(self, message: QueueMessage) -> None:
        """Processing succeeded: delete the message."""

    @abstractmethod
    def nack(self, message: QueueMessage, error: str) -> None:
        """Processing failed: make visible again (or dead-letter after max attempts)."""

    def release(self, message: QueueMessage, error: str) -> None:
        """Put back right away without counting the attempt (setup problem, not the job's fault)."""
        self.nack(message, error)


class StdoutQueue(JobQueue):
    """Prints payloads. Handy for `run_scrape --queue stdout` parser checks."""

    def publish(self, payload: dict) -> str | None:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return payload.get("job_id")

    def receive(self, max_messages: int = 1) -> list[QueueMessage]:
        return []

    def ack(self, message: QueueMessage) -> None:
        pass

    def nack(self, message: QueueMessage, error: str) -> None:
        pass
