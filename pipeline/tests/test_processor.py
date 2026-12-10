"""Processor + Lambda handler logic with Gemini, CV renderer, Gmail and Mongo mocked."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

os.environ["MONGODB_URI"] = ""

from pipeline.config import settings  # noqa: E402
from pipeline.functions import apply_handler  # noqa: E402
from pipeline.workers import processor  # noqa: E402

JOB = {"job_id": "abc123", "source": "careers24", "title": "Junior Developer", "company": "Acme",
       "url": "https://x/1", "recipient_email": "hr@acme.co.za"}


def analysis(fit=85, should=True, email="hr@acme.co.za"):
    return {"fitScore": fit, "shouldApply": should, "fitReason": "r", "selectedCvFile": "cv.docx",
            "roleTitle": "Junior Developer", "companyName": "Acme", "recipientEmail": email,
            "requiredSubjectLine": "", "matchedKeywords": ["Python"], "updatedProfessionalSummary": "s"}


class FakeDB:
    def __init__(self):
        self.status: dict[str, str] = {}
        self.apps: list[dict] = []
        self.sent = 0
        self.docs: dict[str, dict] = {}

    def pipeline_status(self, job_id):
        return self.status.get(job_id)

    def set_pipeline_status(self, job_id, status, **fields):
        self.status[job_id] = status
        self.docs.setdefault(job_id, {}).update(fields)

    def log_application(self, entry):
        self.apps.append(entry)
        return "app1"

    def sends_today(self):
        return self.sent

    def claim_pipeline_job(self, job_id, from_statuses, to_status):
        if self.status.get(job_id) not in from_statuses:
            return None
        self.status[job_id] = to_status
        return {"job_id": job_id, **self.docs.get(job_id, {})}


class ProcessorTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        patches = [
            mock.patch.object(processor, "db", self.db),
            mock.patch.object(processor.gemini_tailor, "write_email",
                              return_value={"to": "hr@acme.co.za", "subject": "Application", "body": "b"}),
            mock.patch.object(processor, "render_cv_pdf", return_value=b"%PDF-1.7"),
            mock.patch.object(processor, "create_draft", return_value={"id": "d1"}),
            mock.patch.object(processor, "send_draft", return_value={"id": "m1"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(setattr, settings, "SUBMISSION_MODE", settings.SUBMISSION_MODE)
        settings.SUBMISSION_MODE = "draft"

    def run_with(self, a):
        with mock.patch.object(processor.gemini_tailor, "analyze_job", return_value=a):
            return processor.process_job(dict(JOB))

    def test_low_fit_is_skipped(self):
        self.assertEqual(self.run_with(analysis(fit=30))["status"], "skipped_low_fit")
        self.assertEqual(self.db.apps, [])

    def test_no_email_needs_manual_apply(self):
        self.assertEqual(self.run_with(analysis(email=""))["status"], "needs_manual_apply")
        self.assertEqual(self.db.apps, [])

    def test_draft_logs_dashboard_compatible_application(self):
        res = self.run_with(analysis())
        self.assertEqual(res["status"], "drafted")
        app = self.db.apps[0]
        self.assertEqual((app["status"], app["draftId"], app["selectedCvFile"]), ("drafted", "d1", "cv.docx"))

    def test_send_mode_and_daily_cap(self):
        settings.SUBMISSION_MODE = "send"
        self.assertEqual(self.run_with(analysis())["status"], "submitted")
        self.db.status.clear()
        self.db.sent = settings.DAILY_SEND_CAP
        self.assertEqual(self.run_with(analysis())["status"], "drafted")

    def test_redelivery_is_idempotent(self):
        self.run_with(analysis())
        res = self.run_with(analysis())
        self.assertTrue(res["skipped"])
        self.assertEqual(len(self.db.apps), 1)

    def test_rejected_key_is_config_error_not_failure(self):
        err = RuntimeError("400 INVALID_ARGUMENT. {'reason': 'API_KEY_INVALID'}")
        with mock.patch.object(processor.gemini_tailor, "analyze_job", side_effect=err):
            with self.assertRaises(processor.ConfigError) as ctx:
                processor.process_job(dict(JOB))
        self.assertIn("aistudio.google.com", str(ctx.exception))
        self.assertEqual(self.db.status["abc123"], "queued")   # not marked failed; retried after the key is fixed

    def test_gemini_failure_is_retryable(self):
        with mock.patch.object(processor.gemini_tailor, "analyze_job", side_effect=RuntimeError("quota")):
            with self.assertRaises(processor.RetryableError):
                processor.process_job(dict(JOB))


    def test_review_mode_waits_for_click_then_apply_sends(self):
        settings.SUBMISSION_MODE = "review"
        res = self.run_with(analysis())
        self.assertEqual(res["status"], "ready_for_review")
        self.assertEqual(self.db.apps, [])                       # nothing sent yet
        processor.create_draft.assert_not_called()
        out = processor.apply_job("abc123", subject="Edited subject")
        self.assertEqual(out["status"], "submitted")
        self.assertEqual(self.db.apps[0]["subject"], "Edited subject")
        self.assertEqual(self.db.apps[0]["status"], "submitted")
        with self.assertRaises(processor.ApplyError):           # double click
            processor.apply_job("abc123")
        self.assertEqual(len(self.db.apps), 1)

    def test_apply_rejects_bad_recipient(self):
        settings.SUBMISSION_MODE = "review"
        self.run_with(analysis())
        with self.assertRaises(processor.ApplyError):
            processor.apply_job("abc123", to="not-an-email")
        self.assertEqual(self.db.status["abc123"], "ready_for_review")

    def test_mark_applied_for_site_only_jobs(self):
        settings.SUBMISSION_MODE = "review"
        self.run_with(analysis(email=""))
        self.assertEqual(processor.mark_applied("abc123")["status"], "applied_manually")
        self.assertEqual(self.db.apps[0]["status"], "submitted")

    def test_pdf_cv_is_attached_as_is(self):
        from pathlib import Path
        from pipeline.workers.cv_library import CvFile
        cv = CvFile("Me_CV_Cloud.pdf", Path("Me_CV_Cloud.pdf"))
        with mock.patch.object(processor, "get_cv", return_value=cv), \
             mock.patch.object(CvFile, "read_bytes", return_value=b"%PDF-real"):
            pdf, name = processor.cv_attachment({"selectedCvFile": "Me_CV_Cloud.pdf"})
        self.assertEqual((pdf, name), (b"%PDF-real", "Me_CV_Cloud.pdf"))
        processor.render_cv_pdf.assert_not_called()


class HandlerTests(unittest.TestCase):
    def test_partial_batch_failures(self):
        def fake(payload):
            if payload["job_id"] == "bad":
                raise processor.RetryableError("x")
            return {"status": "drafted"}

        event = {"Records": [{"messageId": "1", "body": json.dumps({"job_id": "ok"})},
                             {"messageId": "2", "body": json.dumps({"job_id": "bad"})},
                             {"messageId": "3", "body": "not json"}]}
        with mock.patch.object(apply_handler, "process_job", side_effect=fake):
            out = apply_handler.handler(event, None)
        # retryable -> reported; malformed -> logged, not retried forever
        self.assertEqual(out, {"batchItemFailures": [{"itemIdentifier": "2"}]})


if __name__ == "__main__":
    unittest.main()
