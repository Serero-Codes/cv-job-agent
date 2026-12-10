"""Environment-driven settings. Every knob has a safe default for Phase 2 testing."""
from __future__ import annotations

import os
from pathlib import Path

try:  # python-dotenv is optional in Lambda
    from dotenv import load_dotenv

    _PIPELINE_DIR = Path(__file__).resolve().parents[1]
    load_dotenv(_PIPELINE_DIR / ".env")          # pipeline/.env (pipeline-only keys)
    load_dotenv(_PIPELINE_DIR.parent / ".env")   # root .env (shared GEMINI/MONGO keys)
except ImportError:  # pragma: no cover
    pass


def current(name: str) -> str:
    """Latest value from pipeline/.env or the root .env (so edits apply without a restart)."""
    try:
        from dotenv import dotenv_values

        here = Path(__file__).resolve().parents[1]
        for f in (here / ".env", here.parent / ".env"):
            if f.exists():
                value = dotenv_values(f).get(name)
                if value:
                    return value.strip()
    except ImportError:  # pragma: no cover
        pass
    return os.getenv(name, "").strip()


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _list(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.replace("\n", ",").split(",") if item.strip()]


# --- Phase 2: strict limits (start tiny, raise once parsing is verified) -------------
MAX_JOBS_PER_RUN = _int("MAX_JOBS_PER_RUN", 8)
MAX_JOBS_PER_SOURCE = _int("MAX_JOBS_PER_SOURCE", 3)
MAX_REQUESTS_PER_RUN = _int("MAX_REQUESTS_PER_RUN", 70)
# Each board gets its own share, so the first one can't use up the whole run
MAX_REQUESTS_PER_SOURCE = _int("MAX_REQUESTS_PER_SOURCE", 20)
# Detail-page checks for titles with no junior/senior word ("Software Developer") per source
MAX_UNLABELLED_CHECKS_PER_SOURCE = _int("MAX_UNLABELLED_CHECKS_PER_SOURCE", 4)
MIN_DELAY_SECONDS = _float("MIN_DELAY_SECONDS", 3.0)
MAX_DELAY_SECONDS = _float("MAX_DELAY_SECONDS", 6.0)
REQUEST_TIMEOUT = _float("REQUEST_TIMEOUT", 20.0)
MAX_RETRIES = _int("MAX_RETRIES", 2)
HOST_BLOCK_THRESHOLD = _int("HOST_BLOCK_THRESHOLD", 2)  # blocks before a host is skipped for the run
RESPECT_ROBOTS_TXT = _bool("RESPECT_ROBOTS_TXT", True)
FETCH_DETAIL_PAGES = _bool("FETCH_DETAIL_PAGES", True)

# --- Proxies --------------------------------------------------------------------------
# Comma/newline separated: http://user:pass@host:port, socks5://host:port, ...
PROXY_LIST = _list("PROXY_LIST")
PROXY_FILE = os.getenv("PROXY_FILE", "")
PROXY_COOLDOWN_SECONDS = _int("PROXY_COOLDOWN_SECONDS", 300)
ALLOW_DIRECT_FALLBACK = _bool("ALLOW_DIRECT_FALLBACK", True)  # use no proxy when all are cooling down

# --- Filters --------------------------------------------------------------------------
ALLOW_REMOTE = _bool("ALLOW_REMOTE", True)
ALLOW_UNSPECIFIED_LOCATION = _bool("ALLOW_UNSPECIFIED_LOCATION", False)
REQUIRE_ROLE_MATCH = _bool("REQUIRE_ROLE_MATCH", True)
# Keep roles that ask for at most this many years of experience (0-2 by default)
MAX_EXPERIENCE_YEARS = _float("MAX_EXPERIENCE_YEARS", 2)
# Also consider titles with no junior/senior word ("Software Developer") and decide from the
# experience stated in the description. Costs one extra detail-page request per such card.
ALLOW_UNLABELLED_TITLES = _bool("ALLOW_UNLABELLED_TITLES", True)

# --- Web search discovery -------------------------------------------------------------
SEARCH_PROVIDER = os.getenv("SEARCH_PROVIDER", "google_cse")  # google_cse | duckduckgo
GOOGLE_CSE_KEY = os.getenv("GOOGLE_CSE_KEY", "")
GOOGLE_CSE_CX = os.getenv("GOOGLE_CSE_CX", "")
MAX_SEARCH_QUERIES_PER_RUN = _int("MAX_SEARCH_QUERIES_PER_RUN", 2)
MAX_CAREER_PAGES_PER_RUN = _int("MAX_CAREER_PAGES_PER_RUN", 3)

# --- MongoDB (same cluster/db as dbAnalytics.js) --------------------------------------
MONGODB_URI = os.getenv("MONGODB_URI", "")
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "cv_job_agent")

# --- Queue ----------------------------------------------------------------------------
QUEUE_BACKEND = os.getenv("QUEUE_BACKEND", "mongo")  # mongo | sqs | stdout
SQS_QUEUE_URL = os.getenv("SQS_QUEUE_URL", "")
AWS_REGION = os.getenv("AWS_REGION", "af-south-1")
QUEUE_VISIBILITY_SECONDS = _int("QUEUE_VISIBILITY_SECONDS", 300)
QUEUE_MAX_ATTEMPTS = _int("QUEUE_MAX_ATTEMPTS", 3)

# --- Gemini ---------------------------------------------------------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MIN_FIT_SCORE = _int("MIN_FIT_SCORE", 60)

# --- CV rendering (reuses the existing Node server's /api/preview-cv) ------------------
CV_RENDER_URL = os.getenv("CV_RENDER_URL", "http://localhost:3000").rstrip("/")
CV_RENDER_TIMEOUT = _float("CV_RENDER_TIMEOUT", 90.0)
TEMPLATES_DIR = os.getenv(
    "TEMPLATES_DIR", str(Path(__file__).resolve().parents[2] / "templates")
)
# Folder with the ready-made CV PDFs. Gemini reads every CV here and picks the closest match,
# and that PDF is attached as-is. Falls back to templates/*.docx when no PDFs are found.
CV_DIR = os.getenv("CV_DIR") or str(Path(__file__).resolve().parents[2] / "cvs")

# --- Submission -----------------------------------------------------------------------
# review -> prepare everything, then wait for your one click in the review page [default]
# draft  -> Gmail draft only (you send it from Gmail)
# send   -> send immediately, no review (gmail.compose scope allows this)
# dryrun -> generate everything, submit nothing, log result
SUBMISSION_MODE = os.getenv("SUBMISSION_MODE", "review")
DAILY_SEND_CAP = _int("DAILY_SEND_CAP", 10)
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GMAIL_REFRESH_TOKEN = os.getenv("GMAIL_REFRESH_TOKEN", "")

# --- Apply on the job site (browser automation, runs on your computer) -----------------
# msedge | chrome : uses the browser already installed, with its own profile in pipeline/.browser-profile
SITE_APPLY_BROWSER = os.getenv("SITE_APPLY_BROWSER", "msedge")
# false: fill the form and stop so you check it and click Submit [default]
# true : click Submit when all required fields are filled and there is no CAPTCHA
SITE_APPLY_AUTO_SUBMIT = _bool("SITE_APPLY_AUTO_SUBMIT", False)
SITE_APPLY_LOGIN_WAIT_SECONDS = _int("SITE_APPLY_LOGIN_WAIT_SECONDS", 300)
SITE_APPLY_HEADLESS = _bool("SITE_APPLY_HEADLESS", False)  # only for automated tests

# --- Review page (python -m pipeline.review_app) ---------------------------------------
# Find jobs automatically continues with Gemini matching, so found jobs land in the right tab
AUTO_MATCH_AFTER_FIND = _bool("AUTO_MATCH_AFTER_FIND", True)
REVIEW_HOST = os.getenv("REVIEW_HOST", "127.0.0.1")
REVIEW_PORT = _int("REVIEW_PORT", 5055)
# Pages allowed to embed the review page (the Node app's "Job scraper & apply" tab)
REVIEW_FRAME_ANCESTORS = _list("REVIEW_FRAME_ANCESTORS") or ["http://localhost:3000", "http://127.0.0.1:3000"]
