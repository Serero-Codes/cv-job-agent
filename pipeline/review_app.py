"""Local review page: see the matched jobs, check the email and chosen CV, apply with one click.

  python -m pipeline.review_app          # http://127.0.0.1:5055

Buttons on the page:
  Find jobs   -> runs the scrapers (CareerJunction, Careers24, Pnet, career pages) into the queue
  Match CVs   -> Gemini compares each queued job with all CVs and writes the email
  Apply       -> sends that email from your Gmail with the chosen CV PDF, logs to `applications`
  Mark applied / Skip -> for postings you apply to on the site yourself, or don't want

Binds to 127.0.0.1 only: it can send email as you, so do not expose it to a network.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, request, send_file

from pipeline import run_scrape
from pipeline.common import db
from pipeline.config import settings
from pipeline.messaging import get_queue
from pipeline.workers import processor
from pipeline.workers.cv_library import list_cvs

log = logging.getLogger("pipeline.review_app")
app = Flask(__name__)
PAGE = Path(__file__).resolve().parent / "review" / "index.html"

VIEWS = {
    "new": ["queued", "processing", "failed"],
    "review": ["ready_for_review", "apply_failed"],
    "manual": ["needs_manual_apply"],
    "applied": ["submitted", "drafted", "applied_manually"],
    "skipped": ["skipped_low_fit", "skipped_by_user"],
}

_task = {"running": False, "step": "", "message": "", "finished_at": None, "geminiError": "", "lastError": ""}


class _Stop(Exception):
    """End the current run early (setup problem)."""
_task_lock = threading.Lock()


def _say(message: str) -> None:
    _task["message"] = message


def _match(limit: int) -> str:
    """Gemini-match up to `limit` queued jobs; never sends anything."""
    settings.SUBMISSION_MODE = "review"
    queue = get_queue()
    done: dict[str, int] = {}
    labels = {"ready_for_review": "ready to apply", "needs_manual_apply": "to apply on site",
              "skipped_low_fit": "weak match", "error": "will retry"}
    for n in range(1, limit + 1):
        messages = queue.receive(1)
        if not messages:
            break
        for m in messages:
            _say(f"Matching job {n}: {m.body.get('title', '')[:60]} @ {m.body.get('company', '')}…")
            try:
                status = processor.process_job(m.body).get("status", "?")
                done[status] = done.get(status, 0) + 1
                queue.ack(m)
            except processor.ConfigError as exc:
                queue.release(m, str(exc))
                _task["geminiError"] = str(exc)
                raise _Stop(str(exc)) from None
            except processor.RetryableError as exc:
                queue.nack(m, str(exc))
                done["error"] = done.get("error", 0) + 1
                _task["lastError"] = str(exc)[:300]
        _task["geminiError"] = ""
    if not done:
        return "no new jobs waiting to be matched"
    total = sum(done.values())
    return f"{total} job(s) matched: " + ", ".join(f"{v} {labels.get(k, k)}" for k, v in done.items())


def _run_task(step: str, limit: int) -> None:
    try:
        if step == "scrape":
            summary = run_scrape.run(run_scrape.ALL_SOURCES, limit, progress=_say)
            found = summary.get("enqueued", 0)
            if found and settings.AUTO_MATCH_AFTER_FIND:
                _task["step"] = "match"
                result = _match(found + 5)
                msg = f"Found {found} new job(s). {result[0].upper() + result[1:]}."
            elif found:
                msg = f"Found {found} new job(s). Click “Match CVs” to score them."
            else:
                msg = "No new jobs this time (everything found was already in your list). Try again later."
        else:
            result = _match(limit)
            msg = result[0].upper() + result[1:] + "."
        if _task.get("lastError") and "will retry" in msg:
            msg += f" Last error: {_task['lastError']}"
        _task["message"] = msg
    except _Stop as exc:
        _task["message"] = f"Matching stopped: {exc}"
    except Exception as exc:  # noqa: BLE001 - surfaced on the page
        log.exception("%s failed", step)
        _task["message"] = f"{step} failed: {exc}"
    finally:
        _task.update(running=False, finished_at=time.time())
        _task["lastError"] = ""


@app.before_request
def local_only():
    # Block other websites from driving this page: DNS-rebinding (Host check) and
    # cross-site form posts (JSON content type forces a CORS preflight they can't pass).
    host = (request.host or "").rsplit(":", 1)[0]
    if host not in ("127.0.0.1", "localhost"):
        return jsonify({"error": "forbidden host"}), 403
    if request.method == "POST" and not request.is_json:
        return jsonify({"error": "JSON body required"}), 415
    return None


@app.after_request
def frame_policy(resp):
    # Only the main app (localhost:3000 by default) may show this page inside its "Job scraper" tab
    resp.headers["Content-Security-Policy"] = "frame-ancestors 'self' " + " ".join(settings.REVIEW_FRAME_ANCESTORS)
    return resp


@app.get("/")
def index():
    return send_file(PAGE)


@app.get("/api/summary")
def summary():
    return jsonify({
        "counts": db.pipeline_status_counts(),
        "cvs": [{"file": c.filename, "label": c.label, "pdf": c.is_pdf} for c in list_cvs()],
        "sendsToday": db.sends_today(), "dailyCap": settings.DAILY_SEND_CAP,
        "minFit": settings.MIN_FIT_SCORE, "maxYears": settings.MAX_EXPERIENCE_YEARS,
        "gmailReady": bool(settings.current("GMAIL_REFRESH_TOKEN") or settings.GMAIL_REFRESH_TOKEN),
        "geminiReady": bool(settings.current("GEMINI_API_KEY")) and not _task["geminiError"],
        "geminiError": _task["geminiError"],
        "dbReady": db.get_db() is not None, "task": _task,
        "siteAutoSubmit": settings.SITE_APPLY_AUTO_SUBMIT,
    })


@app.get("/api/jobs")
def jobs():
    view = request.args.get("view", "review")
    return jsonify(db.list_pipeline_jobs(VIEWS.get(view, VIEWS["review"])))


def _action(fn, job_id, **kw):
    try:
        return jsonify(fn(job_id, **kw))
    except processor.ApplyError as exc:
        return jsonify({"error": str(exc)}), 409


@app.post("/api/jobs/<job_id>/apply")
def apply(job_id):
    data = request.get_json(silent=True) or {}
    return _action(processor.apply_job, job_id, to=data.get("to"), subject=data.get("subject"),
                   body=data.get("body"))


@app.post("/api/jobs/<job_id>/mark-applied")
def mark_applied(job_id):
    return _action(processor.mark_applied, job_id)


@app.post("/api/jobs/<job_id>/skip")
def skip(job_id):
    return _action(processor.skip_job, job_id)


@app.post("/api/jobs/<job_id>/site-apply")
def site_apply(job_id):
    return _action(processor.site_apply_job, job_id)


@app.get("/api/jobs/<job_id>/site-apply")
def site_apply_status(job_id):
    return jsonify(processor.site_apply_status(job_id))


@app.post("/api/run/<step>")
def run_step(step):
    if step not in ("scrape", "match"):
        return jsonify({"error": "unknown step"}), 404
    limit = max(1, min(int((request.get_json(silent=True) or {}).get("limit") or settings.MAX_JOBS_PER_RUN), 50))
    with _task_lock:
        if _task["running"]:
            return jsonify({"error": f"'{_task['step']}' is still running"}), 409
        _task.update(running=True, step=step, message="Running...", finished_at=None)
    threading.Thread(target=_run_task, args=(step, limit), daemon=True).start()
    return jsonify(_task)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if db.get_db() is None:
        raise SystemExit("MONGODB_URI is not set. The review page reads and writes MongoDB.")
    print(f"Review page: http://{settings.REVIEW_HOST}:{settings.REVIEW_PORT}")
    app.run(host=settings.REVIEW_HOST, port=settings.REVIEW_PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
