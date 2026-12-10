"""Local apply worker: pulls from the configured queue and runs the same processor
as the Lambda. Useful with QUEUE_BACKEND=mongo during development.

  python -m pipeline.run_worker --once              # process up to 1 message then exit
  python -m pipeline.run_worker --mode dryrun --once
  python -m pipeline.run_worker                     # poll forever
"""
from __future__ import annotations

import argparse
import json
import logging
import time

from pipeline.config import settings
from pipeline.messaging import get_queue
from pipeline.workers.processor import RetryableError, process_job

log = logging.getLogger("pipeline.run_worker")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--once", action="store_true")
    p.add_argument("--batch", type=int, default=1)
    p.add_argument("--mode", choices=["draft", "send", "dryrun"], help="override SUBMISSION_MODE")
    p.add_argument("--queue", choices=["mongo", "sqs"])
    p.add_argument("--idle-sleep", type=float, default=30)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.mode:
        settings.SUBMISSION_MODE = args.mode

    queue = get_queue(args.queue)
    while True:
        messages = queue.receive(args.batch)
        for msg in messages:
            try:
                print(json.dumps(process_job(msg.body), indent=2, default=str))
                queue.ack(msg)
            except RetryableError as exc:
                log.warning("retryable: %s", exc)
                queue.nack(msg, str(exc))
            except Exception as exc:  # noqa: BLE001
                log.exception("non-retryable")
                queue.nack(msg, f"fatal: {exc}")
        if args.once:
            return 0
        if not messages:
            time.sleep(args.idle_sleep)


if __name__ == "__main__":
    raise SystemExit(main())
