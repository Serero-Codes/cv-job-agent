"""Site-apply form filling: field classification (fast) + a real headless run on local fixtures."""
from __future__ import annotations

import pathlib
import tempfile
import time
import unittest

from pipeline.site_apply import filler

FIX = pathlib.Path(__file__).resolve().parent / "fixtures"
CV = pathlib.Path(__file__).resolve().parents[2] / "templates" / "Serero_Immanuel_Mokwena_CV_Software_Engineering.docx"


def field(label="", type="text", tag="input", name="", placeholder=""):
    return {"label": label, "type": type, "tag": tag, "name": name, "id": "", "placeholder": placeholder, "aria": ""}


class ClassifyTests(unittest.TestCase):
    def test_common_fields(self):
        cases = {
            ("First Name*", "text", "input"): "first_name",
            ("Surname", "text", "input"): "last_name",
            ("Email address", "text", "input"): "email",
            ("Cell number", "text", "input"): "phone",
            ("LinkedIn Profile", "text", "input"): "linkedin",
            ("Upload your CV", "file", "input"): "cv_file",
            ("Cover letter - attach", "file", "input"): "cover_letter_file",
            ("Why are you a fit for this role?", "textarea", "textarea"): "cover_letter",
            ("Country", "text", "input"): "country",
        }
        for (label, type_, tag), want in cases.items():
            self.assertEqual(filler.classify(field(label, type_, tag)), want, label)

    def test_screening_and_consent_left_for_user(self):
        self.assertIsNone(filler.classify(field("I agree to the privacy policy", "checkbox")))
        self.assertIsNone(filler.classify(field("Salary expectation")))
        self.assertIsNone(filler.classify(field("Have you informed your manager?")))
        self.assertIsNone(filler.classify(field("Password", "password")))


def _browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            pw.chromium.launch(channel="msedge", headless=True).close()
        return True
    except Exception:  # noqa: BLE001
        return False


@unittest.skipUnless(_browser_available(), "Playwright + Edge not available")
class BrowserRunTests(unittest.TestCase):
    def run_site(self, page: str, auto: bool) -> dict:
        from pipeline.config import settings
        from pipeline.site_apply import runner

        settings.SITE_APPLY_HEADLESS, settings.SITE_APPLY_AUTO_SUBMIT = True, auto
        runner.PROFILE_DIR = pathlib.Path(tempfile.mkdtemp()) / "profile"
        done: dict = {}
        jid = f"{page}-{auto}"
        runner.submit(jid, (FIX / page).as_uri(), str(CV), "Letter", on_done=lambda j, s: done.__setitem__(j, s))
        for _ in range(90):
            if jid in done:
                return done[jid]
            time.sleep(0.5)
        self.fail("site apply did not finish")

    def test_clicks_apply_fills_and_leaves_questions(self):
        s = self.run_site("job_page.html", auto=True)
        self.assertEqual(s["state"], "filled")          # not submitted: required questions remain
        self.assertTrue(s["cvAttached"])
        self.assertEqual(len(s["filled"]), 9)
        self.assertEqual(s["missing"], ["Salary expectation *", "I agree to the privacy policy"])

    def test_auto_submit_when_complete(self):
        self.assertEqual(self.run_site("apply_form_simple.html", auto=True)["state"], "submitted")


if __name__ == "__main__":
    unittest.main()
