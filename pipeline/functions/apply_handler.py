"""AWS Lambda: SQS-triggered apply worker.

Uses partial batch responses (FunctionResponseTypes: ReportBatchItemFailures) so one
bad message doesn't redeliver the whole batch. Non-retryable errors are swallowed and
logged to MongoDB (pipeline_jobs.status = failed) instead of looping to the DLQ.
"""
from __future__ import annotations

import json
import logging

from pipeline.workers.processor import RetryableError, process_job

log = logging.getLogger()
log.setLevel(logging.INFO)


def handler(event, context):  # noqa: ARG001
    failures = []
    for record in event.get("Records", []):
        try:
            payload = json.loads(record["body"])
            result = process_job(payload)
            log.info("processed %s", json.dumps(result, default=str))
        except RetryableError as exc:
            log.warning("retryable failure for %s: %s", record.get("messageId"), exc)
            failures.append({"itemIdentifier": record["messageId"]})
        except Exception:  # noqa: BLE001 - bad payload etc. -> don't retry forever
            log.exception("non-retryable failure for %s", record.get("messageId"))
    return {"batchItemFailures": failures}
