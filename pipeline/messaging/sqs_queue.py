"""Amazon SQS backend. In production the apply Lambda is triggered by SQS directly
(see infra/template.yaml); receive/ack/nack here are for local polling and tests.
Retries + dead-lettering are handled by the queue's RedrivePolicy.
"""
from __future__ import annotations

import json

from pipeline.config import settings
from pipeline.messaging.base import JobQueue, QueueMessage


class SQSQueue(JobQueue):
    def __init__(self, queue_url: str | None = None):
        import boto3

        self.url = queue_url or settings.SQS_QUEUE_URL
        if not self.url:
            raise RuntimeError("QUEUE_BACKEND=sqs requires SQS_QUEUE_URL")
        self.sqs = boto3.client("sqs", region_name=settings.AWS_REGION)
        self.fifo = self.url.endswith(".fifo")

    def publish(self, payload: dict) -> str | None:
        kwargs = {"QueueUrl": self.url, "MessageBody": json.dumps(payload, ensure_ascii=False),
                  "MessageAttributes": {"source": {"DataType": "String", "StringValue": payload.get("source", "")}}}
        if self.fifo:  # FIFO queues de-duplicate on job_id for 5 minutes
            kwargs["MessageGroupId"] = payload.get("source", "jobs")
            kwargs["MessageDeduplicationId"] = payload["job_id"]
        return self.sqs.send_message(**kwargs)["MessageId"]

    def receive(self, max_messages: int = 1) -> list[QueueMessage]:
        resp = self.sqs.receive_message(
            QueueUrl=self.url, MaxNumberOfMessages=min(max_messages, 10), WaitTimeSeconds=10,
            VisibilityTimeout=settings.QUEUE_VISIBILITY_SECONDS, AttributeNames=["ApproximateReceiveCount"])
        return [QueueMessage(body=json.loads(m["Body"]), receipt=m["ReceiptHandle"],
                             attempts=int(m["Attributes"].get("ApproximateReceiveCount", 1)))
                for m in resp.get("Messages", [])]

    def ack(self, message: QueueMessage) -> None:
        self.sqs.delete_message(QueueUrl=self.url, ReceiptHandle=message.receipt)

    def nack(self, message: QueueMessage, error: str) -> None:
        # Make it visible again soon; the RedrivePolicy moves it to the DLQ after maxReceiveCount
        self.sqs.change_message_visibility(QueueUrl=self.url, ReceiptHandle=message.receipt,
                                           VisibilityTimeout=min(60 * 2 ** message.attempts, 43200))
