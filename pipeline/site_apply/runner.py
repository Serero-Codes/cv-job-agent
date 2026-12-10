"""Apply on the job site itself, in a real browser window on your computer.

How it works
------------
* Opens Edge (or Chrome) with its own profile in ``pipeline/.browser-profile``. You log in to
  CareerJunction / Pnet / Careers24 in that window once; the sites remember you. No passwords
  are stored by the pipeline.
* Goes to the job, clicks the site's Apply button, and fills the form: name, email, phone,
  location, LinkedIn/GitHub, the chosen CV file and a Gemini-written cover letter.
* If a login page appears it waits for you to log in, then carries on.
* CAPTCHAs, consent boxes and screening questions are always left for you.
* SITE_APPLY_AUTO_SUBMIT=false (default): stops with the form filled so you check it and click
  Submit yourself. true: clicks Submit when every required field is filled and there is no
  CAPTCHA, then waits for the site's confirmation before recording the application.

Playwright's sync API is not thread-safe, so one background thread owns the browser and
runs jobs one at a time.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from pipeline.config import settings
from pipeline.config.applicant import applicant
from pipeline.site_apply import filler

log = logging.getLogger(__name__)
PROFILE_DIR = Path(__file__).resolve().parents[1] / ".browser-profile"

# job_id -> {"state": ..., "message": ..., "filled": [...], "missing": [...]}
STATUS: dict[str, dict] = {}


def _set(job_id: str, state: str, message: str, **extra) -> None:
    STATUS[job_id] = {"state": state, "message": message, "at": time.time(), **extra}
    log.info("[site-apply %s] %s: %s", job_id, state, message)


class _BrowserWorker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="site-apply-browser")
        self.tasks: queue.Queue = queue.Queue()
        self._pw = None
        self._ctx = None

    # ---- browser lifecycle -----------------------------------------------------------
    def browser_context(self):
        if self._ctx is not None:
            try:
                _ = self._ctx.pages  # raises if the window was closed
                return self._ctx
            except Exception:  # noqa: BLE001
                self._ctx = None
        if self._pw is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(PROFILE_DIR), channel=settings.SITE_APPLY_BROWSER, headless=settings.SITE_APPLY_HEADLESS,
            viewport=None, args=["--start-maximized"], accept_downloads=False,
        )
        self._ctx.set_default_timeout(15000)
        return self._ctx

    def run(self):
        while True:
            fn, args = self.tasks.get()
            try:
                fn(self, *args)
            except Exception as exc:  # noqa: BLE001 - report, keep the worker alive
                log.exception("site-apply task failed")
                job_id = args[0] if args else "?"
                _set(job_id, "error", f"Something went wrong: {exc}")
                if job_id != "?" and _on_done:
                    _on_done(job_id, STATUS[job_id])


_worker: _BrowserWorker | None = None
_worker_lock = threading.Lock()
_on_done = None  # callback(job_id, status) set by the review app


def _get_worker() -> _BrowserWorker:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = _BrowserWorker()
            _worker.start()
        return _worker


def submit(job_id: str, url: str, cv_path: str | None, cover_letter: str, on_done=None) -> None:
    """Queue a site application; progress is reported in STATUS[job_id]."""
    global _on_done
    _on_done = on_done
    _set(job_id, "queued", "Opening the browser…")
    _get_worker().tasks.put((_apply, (job_id, url, cv_path, cover_letter)))


# ---- the actual flow (runs on the browser thread) -----------------------------------
def _wait_for_login(page, job_id: str) -> bool:
    _set(job_id, "waiting_login", "Log in to the site in the browser window. Filling continues automatically.")
    deadline = time.time() + settings.SITE_APPLY_LOGIN_WAIT_SECONDS
    while time.time() < deadline:
        page.wait_for_timeout(2000)
        if not filler.needs_login(page):
            page.wait_for_timeout(2000)  # let the post-login redirect settle
            return True
    return False


def _apply(worker: _BrowserWorker, job_id: str, url: str, cv_path: str | None, cover_letter: str) -> None:
    ctx = worker.browser_context()
    page = ctx.new_page()
    page.bring_to_front()
    _set(job_id, "opening", "Opening the job page…")
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)

    values = {**applicant(), "cover_letter": cover_letter}
    for step in range(4):  # job page -> (login) -> apply form, possibly via a new tab or an ATS
        if filler.needs_login(page) and not filler.has_application_form(page):
            if not _wait_for_login(page, job_id):
                _set(job_id, "needs_you", "Timed out waiting for login. Log in, then click Auto-fill again.")
                return _done(job_id)
            continue
        if filler.has_application_form(page):
            break
        button = filler.find_button(page, filler.APPLY_BUTTON)
        if button is None:
            break
        _set(job_id, "opening", "Clicking the site's Apply button…")
        try:
            with ctx.expect_page(timeout=5000) as new_page:
                button.click()
            page = new_page.value  # apply opened in a new tab
        except Exception:  # noqa: BLE001 - same tab navigation (or nothing new opened)
            pass
        page.bring_to_front()
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(2500)

    if not filler.has_application_form(page):
        _set(job_id, "needs_you", "Couldn't find the application form automatically. The page is open: "
                                  "finish the application yourself, then click “I applied on the site”.")
        return _done(job_id)

    _set(job_id, "filling", "Filling in your details…")
    report = filler.fill_page(page, values, cv_path)
    captcha = filler.has_captcha(page)
    extra = {"filled": report.filled, "missing": report.missing_required, "cvAttached": report.cv_attached,
             "captcha": captcha, "url": page.url}

    if settings.SITE_APPLY_AUTO_SUBMIT and not captcha and not report.missing_required and report.cv_attached:
        button = filler.find_button(page, filler.SUBMIT_BUTTON)
        if button is not None:
            _set(job_id, "submitting", "Submitting the application…", **extra)
            button.click()
            for _ in range(10):
                page.wait_for_timeout(1500)
                if filler.page_confirms_submission(page):
                    _set(job_id, "submitted", "Submitted: the site confirmed your application.", **extra)
                    return _done(job_id)
            _set(job_id, "needs_you", "Clicked Submit but saw no confirmation. Check the browser window.", **extra)
            return _done(job_id)

    parts = [f"Filled {len(report.filled)} field(s)" + (", CV attached" if report.cv_attached else ", no CV upload found")]
    if captcha:
        parts.append("complete the CAPTCHA")
    if report.missing_required:
        parts.append(f"answer {len(report.missing_required)} question(s) yourself")
    parts.append("then click Submit in the browser and “I applied on the site” here")
    _set(job_id, "filled", ". ".join(parts[:1]) + ". Next: " + ", ".join(parts[1:]) + ".", **extra)
    _done(job_id)


def _done(job_id: str) -> None:
    if _on_done:
        try:
            _on_done(job_id, STATUS[job_id])
        except Exception:  # noqa: BLE001
            log.exception("on_done callback failed")
