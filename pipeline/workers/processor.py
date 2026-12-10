"""Core apply logic, shared by the serverless handler, the local worker and the review page.

process_job (queue worker):
    payload -> idempotency check -> Gemini compares the job with every CV (fit gate) ->
    Gemini writes the email -> then, by SUBMISSION_MODE:
        review  -> saved as ready_for_review; nothing leaves until you click Apply  [default]
        draft   -> Gmail draft
        send    -> sent straight away (daily cap)
        dryrun  -> nothing submitted
apply_job (review page "Apply" click):
    ready_for_review -> chosen CV PDF attached -> Gmail send -> logged to `applications`
"""
from __future__ import annotations

import logging
import re

from pipeline.common import db
from pipeline.config import settings
from pipeline.workers import gemini_tailor
from pipeline.workers.cv_client import render_cv_pdf
from pipeline.workers.cv_library import get_cv
from pipeline.workers.gmail import build_raw_message, create_draft, send_draft

log = logging.getLogger(__name__)

TERMINAL_STATUSES = {"drafted", "submitted", "skipped_low_fit", "needs_manual_apply", "dryrun",
                     "ready_for_review", "applying", "skipped_by_user", "applied_manually"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RetryableError(RuntimeError):
    """Raise to make the queue redeliver the message."""


class ConfigError(RetryableError):
    """Setup problem (e.g. Gemini key rejected). Put the job back without using up a retry."""


class ApplyError(RuntimeError):
    """A review-page action that cannot go ahead (shown to the user)."""


def _job_info(payload: dict) -> dict:
    """What the review page needs to show the posting."""
    return {
        "title": payload.get("title"), "company": payload.get("company"), "url": payload.get("url"),
        "applyUrl": payload.get("apply_url") or payload.get("url"), "source": payload.get("source"),
        "location": payload.get("location"), "region": payload.get("region"),
        "posted": payload.get("posted"), "salary": payload.get("salary"),
        "experienceMin": payload.get("experience_min"), "experienceText": payload.get("experience_text"),
        "description": (payload.get("description") or "")[:4000],
    }


def _analysis_fields(analysis: dict) -> dict:
    return {
        "fitScore": int(analysis.get("fitScore") or 0), "fitReason": analysis.get("fitReason"),
        "selectedCvFile": analysis.get("selectedCvFile"), "selectionReason": analysis.get("selectionReason"),
        "cvScores": analysis.get("cvScores") or [], "matchedKeywords": analysis.get("matchedKeywords") or [],
        "missingKeywords": analysis.get("missingKeywords") or [],
        "experienceRequiredYears": analysis.get("experienceRequiredYears"), "analysis": analysis,
    }


def cv_attachment(analysis: dict) -> tuple[bytes, str]:
    """The chosen CV as PDF bytes: the ready-made PDF, or (Word only) rendered by the Node app."""
    filename = analysis["selectedCvFile"]
    cv = get_cv(filename)
    if cv is not None and cv.is_pdf:
        return cv.read_bytes(), cv.filename
    pdf = render_cv_pdf(filename, analysis.get("updatedProfessionalSummary") or "")
    return pdf, filename.rsplit(".", 1)[0] + ".pdf"


def _log_application(job_id: str, info: dict, analysis: dict, email: dict, status: str,
                     draft_id: str = "", message_id: str = "") -> str | None:
    return db.log_application({
        "roleTitle": analysis.get("roleTitle") or info.get("title"),
        "companyName": analysis.get("companyName") or info.get("company"),
        "recipientEmail": email.get("to", ""),
        "subject": email.get("subject", ""),
        "selectedCvFile": analysis.get("selectedCvFile", ""),
        "matchedKeywords": analysis.get("matchedKeywords") or [],
        "draftId": draft_id,
        "status": status,
        "jobSource": info.get("source"),
        "jobUrl": info.get("url"),
        "pipelineJobId": job_id,
        "fitScore": analysis.get("fitScore"),
        "gmailMessageId": message_id,
    })


def _submit(job_id: str, info: dict, analysis: dict, email: dict, *, send: bool) -> dict:
    """Gmail draft (+ send), then log. Returns {status, draftId, messageId, applicationId}."""
    pdf, pdf_name = cv_attachment(analysis)
    raw = build_raw_message(email["to"], email["subject"], email["body"], pdf, attachment_name=pdf_name)
    draft = create_draft(raw)
    # Record the draft before anything else can fail, so a retry never makes a second one
    db.set_pipeline_status(job_id, "drafted", draftId=draft["id"])

    status, message_id = "drafted", ""
    if send:
        if db.sends_today() >= settings.DAILY_SEND_CAP:
            log.warning("Daily send cap %s reached; leaving %s as draft", settings.DAILY_SEND_CAP, job_id)
        else:
            try:
                sent = send_draft(draft["id"])
                status, message_id = "submitted", sent.get("id", "")
            except Exception as exc:  # noqa: BLE001 - keep the draft; you can send it from Gmail
                log.warning("Send failed for %s, left as draft: %s", job_id, exc)

    app_id = _log_application(job_id, info, analysis, email, status, draft["id"], message_id)
    db.set_pipeline_status(job_id, status, draftId=draft["id"], applicationId=app_id, gmailMessageId=message_id,
                           recipientEmail=email["to"], subject=email["subject"], email=email)
    return {"status": status, "draftId": draft["id"], "messageId": message_id, "applicationId": app_id}


# ---------------------------------------------------------------------------------------
# Queue worker
# ---------------------------------------------------------------------------------------
def process_job(payload: dict) -> dict:
    job_id = payload["job_id"]
    current = db.pipeline_status(job_id)
    if current in TERMINAL_STATUSES:
        log.info("Job %s already %s; skipping (idempotent redelivery)", job_id, current)
        return {"job_id": job_id, "status": current, "skipped": True}

    info = _job_info(payload)
    db.set_pipeline_status(job_id, "processing", error=None, **info)  # clear any earlier error

    # 1. Gemini compares the posting with every CV ------------------------------------
    try:
        analysis = gemini_tailor.analyze_job(payload)
    except Exception as exc:  # noqa: BLE001 - quota/network errors are worth retrying
        if gemini_tailor.is_config_error(exc):
            db.set_pipeline_status(job_id, "queued", error=gemini_tailor.GEMINI_KEY_HELP)
            raise ConfigError(gemini_tailor.GEMINI_KEY_HELP) from exc
        db.set_pipeline_status(job_id, "failed", error=f"gemini_analyze: {exc}")
        raise RetryableError(f"Gemini analyze failed: {exc}") from exc

    common = _analysis_fields(analysis)
    fit = common["fitScore"]
    if not analysis.get("shouldApply") or fit < settings.MIN_FIT_SCORE:
        db.set_pipeline_status(job_id, "skipped_low_fit", **common)
        return {"job_id": job_id, "status": "skipped_low_fit", "fitScore": fit}

    recipient = (analysis.get("recipientEmail") or "").strip()
    if not recipient:
        # No email route: board "Apply" buttons need you, logged in, on the site.
        db.set_pipeline_status(job_id, "needs_manual_apply", **common)
        return {"job_id": job_id, "status": "needs_manual_apply", "fitScore": fit,
                "selectedCvFile": common["selectedCvFile"]}

    # 2. Email --------------------------------------------------------------------------
    try:
        email = gemini_tailor.write_email(analysis, analysis["selectedCvFile"],
                                          analysis.get("updatedProfessionalSummary") or "")
    except Exception as exc:  # noqa: BLE001
        if gemini_tailor.is_config_error(exc):
            db.set_pipeline_status(job_id, "queued", error=gemini_tailor.GEMINI_KEY_HELP)
            raise ConfigError(gemini_tailor.GEMINI_KEY_HELP) from exc
        db.set_pipeline_status(job_id, "failed", error=f"write_email: {exc}", **common)
        raise RetryableError(str(exc)) from exc

    mode = settings.SUBMISSION_MODE
    if mode == "review":
        db.set_pipeline_status(job_id, "ready_for_review", email=email, **common)
        return {"job_id": job_id, "status": "ready_for_review", "fitScore": fit,
                "selectedCvFile": common["selectedCvFile"]}
    if mode == "dryrun":
        pdf, _ = cv_attachment(analysis)
        db.set_pipeline_status(job_id, "dryrun", email=email, **common)
        return {"job_id": job_id, "status": "dryrun", "email": email, "pdf_bytes": len(pdf)}

    # 3. Automatic submit (draft / send modes) ------------------------------------------
    db.set_pipeline_status(job_id, "processing", email=email, **common)
    try:
        result = _submit(job_id, info, analysis, email, send=(mode == "send"))
    except Exception as exc:  # noqa: BLE001
        if db.pipeline_status(job_id) == "drafted":
            raise  # draft exists; do not redeliver into a duplicate
        db.set_pipeline_status(job_id, "failed", error=f"submit: {exc}", **common)
        raise RetryableError(str(exc)) from exc
    return {"job_id": job_id, "fitScore": fit, **result}


# ---------------------------------------------------------------------------------------
# Review page actions
# ---------------------------------------------------------------------------------------
def apply_job(job_id: str, *, to: str | None = None, subject: str | None = None, body: str | None = None) -> dict:
    """One-click apply: send the prepared email with the chosen CV attached, then log it."""
    if db.sends_today() >= settings.DAILY_SEND_CAP:
        raise ApplyError(f"Daily send limit of {settings.DAILY_SEND_CAP} reached (DAILY_SEND_CAP).")
    doc = db.claim_pipeline_job(job_id, from_statuses=["ready_for_review", "apply_failed"], to_status="applying")
    if doc is None:
        raise ApplyError("This job is not waiting for review (already applied, skipped or in progress).")

    email = dict(doc.get("email") or {})
    email.update({k: v.strip() for k, v in (("to", to), ("subject", subject), ("body", body)) if v})
    analysis = doc.get("analysis") or {}
    if not EMAIL_RE.match(email.get("to", "")):
        db.set_pipeline_status(job_id, "ready_for_review")
        raise ApplyError(f"Recipient email looks invalid: {email.get('to')!r}")
    try:
        result = _submit(job_id, doc, analysis, email, send=True)
    except Exception as exc:  # noqa: BLE001
        if db.pipeline_status(job_id) != "drafted":
            db.set_pipeline_status(job_id, "apply_failed", error=f"apply: {exc}")
        raise ApplyError(f"Sending failed: {exc}") from exc
    return {"job_id": job_id, **result}


def mark_applied(job_id: str) -> dict:
    """For postings without an email: you applied on the site yourself; record it."""
    doc = db.claim_pipeline_job(job_id, from_statuses=["needs_manual_apply", "ready_for_review", "apply_failed"],
                                to_status="applied_manually")
    if doc is None:
        raise ApplyError("This job cannot be marked as applied from its current state.")
    analysis = doc.get("analysis") or {}
    app_id = _log_application(job_id, doc, analysis, {"to": "", "subject": "Applied on company site"},
                              "submitted")
    db.set_pipeline_status(job_id, "applied_manually", applicationId=app_id)
    return {"job_id": job_id, "status": "applied_manually", "applicationId": app_id}


def skip_job(job_id: str) -> dict:
    doc = db.claim_pipeline_job(job_id, from_statuses=["needs_manual_apply", "ready_for_review", "apply_failed",
                                                       "skipped_low_fit"], to_status="skipped_by_user")
    if doc is None:
        raise ApplyError("This job cannot be skipped from its current state.")
    return {"job_id": job_id, "status": "skipped_by_user"}


# ---------------------------------------------------------------------------------------
# Apply on the job site (browser on your computer)
# ---------------------------------------------------------------------------------------
SITE_APPLY_FROM = ["needs_manual_apply", "ready_for_review", "apply_failed"]


def _cover_letter(job_id: str, doc: dict) -> str:
    if doc.get("coverLetter"):
        return doc["coverLetter"]
    if (doc.get("email") or {}).get("body"):
        return doc["email"]["body"]
    analysis = dict(doc.get("analysis") or {})
    analysis["recipientEmail"] = ""
    letter = gemini_tailor.write_email(analysis, analysis.get("selectedCvFile", ""),
                                       analysis.get("updatedProfessionalSummary") or "")["body"]
    db.set_pipeline_status(job_id, doc.get("status", "needs_manual_apply"), coverLetter=letter)
    return letter


def site_apply_job(job_id: str) -> dict:
    """Open the job in the browser and fill its application form (see pipeline.site_apply.runner)."""
    from pipeline.site_apply import runner

    doc = db.get_pipeline_job(job_id)
    if doc is None or doc.get("status") not in SITE_APPLY_FROM:
        raise ApplyError("This job can't be applied to on the site from its current state.")
    if runner.STATUS.get(job_id, {}).get("state") in ("queued", "opening", "waiting_login", "filling", "submitting"):
        raise ApplyError("Already filling this application in the browser.")
    url = doc.get("applyUrl") or doc.get("url")
    if not url:
        raise ApplyError("This job has no link to apply on.")
    cv = get_cv((doc.get("analysis") or {}).get("selectedCvFile") or doc.get("selectedCvFile") or "")
    try:
        letter = _cover_letter(job_id, doc)
    except Exception as exc:  # noqa: BLE001 - still fill the rest of the form
        log.warning("cover letter failed for %s: %s", job_id, exc)
        letter = ""
    previous = doc.get("status")

    def on_done(jid: str, status: dict) -> None:
        db.set_pipeline_status(jid, previous, siteApply=status)
        if status.get("state") == "submitted":
            mark_applied(jid)

    runner.submit(job_id, url, str(cv.path) if cv else None, letter, on_done=on_done)
    db.set_pipeline_status(job_id, previous, siteApply=runner.STATUS[job_id])
    return {"job_id": job_id, **runner.STATUS[job_id]}


def site_apply_status(job_id: str) -> dict:
    from pipeline.site_apply import runner

    return runner.STATUS.get(job_id) or (db.get_pipeline_job(job_id) or {}).get("siteApply") or {}
