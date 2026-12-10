"""Polite, resilient HTTP client used by every scraper.

* Per-host rate limiting with random jitter, plus a hard per-run request budget.
* robots.txt is honoured (RESPECT_ROBOTS_TXT=true by default).
* Rotating proxy pool with cooldown for proxies that fail or get blocked.
* Rotating, internally consistent browser header profiles (UA + client hints + Accept).
* Block detection (403/429/challenge pages/connection resets) -> back off, rotate,
  and after HOST_BLOCK_THRESHOLD blocks stop hitting that host for the rest of the run.

It never attempts to solve CAPTCHAs or JavaScript challenges: a challenge is treated as
"this site does not want automated traffic right now" and the host is skipped.
"""
from __future__ import annotations

import itertools
import logging
import random
import time
import urllib.robotparser
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import requests

from pipeline.config import settings

log = logging.getLogger(__name__)


class BudgetExceeded(RuntimeError):
    """Per-run request budget used up."""


class SourceBudgetExceeded(BudgetExceeded):
    """This source's share of the budget is used up; the run moves on to the next source."""


class HostBlocked(RuntimeError):
    """Host refused us (or is circuit-broken for this run)."""


class DisallowedByRobots(RuntimeError):
    """robots.txt disallows this URL."""


# Each profile is internally consistent: a Chrome UA ships Chrome client hints, Firefox ships none.
HEADER_PROFILES: list[dict[str, str]] = [
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="130", "Google Chrome";v="130", "Not?A_Brand";v="99"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
        "sec-ch-ua": '"Microsoft Edge";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    },
    {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"},
    {"User-Agent": "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"},
    {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15"
    },
]

COMMON_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-ZA,en-GB;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Upgrade-Insecure-Requests": "1",
    "DNT": "1",
}

CHALLENGE_MARKERS = (
    "captcha", "cf-chl", "challenge-platform", "attention required", "access denied",
    "request unsuccessful. incapsula", "/_incapsula_resource", "px-captcha", "are you a robot",
    "unusual traffic",
)


@dataclass
class _Proxy:
    url: str | None  # None = direct connection
    cooldown_until: float = 0.0
    failures: int = 0

    @property
    def label(self) -> str:
        if not self.url:
            return "direct"
        parts = urlsplit(self.url)
        return f"{parts.scheme}://{parts.hostname}:{parts.port}"  # never log credentials


class ProxyPool:
    def __init__(self, proxies: list[str]):
        self._proxies = [_Proxy(p) for p in proxies]
        self._cycle = itertools.cycle(self._proxies) if self._proxies else None
        self._direct = _Proxy(None)

    @classmethod
    def from_settings(cls) -> "ProxyPool":
        proxies = list(settings.PROXY_LIST)
        if settings.PROXY_FILE and Path(settings.PROXY_FILE).exists():
            proxies += [
                line.strip()
                for line in Path(settings.PROXY_FILE).read_text().splitlines()
                if line.strip() and not line.startswith("#")
            ]
        random.shuffle(proxies)
        return cls(proxies)

    def __len__(self) -> int:
        return len(self._proxies)

    def next(self) -> _Proxy:
        if not self._cycle:
            return self._direct
        now = time.time()
        for _ in range(len(self._proxies)):
            proxy = next(self._cycle)
            if proxy.cooldown_until <= now:
                return proxy
        if settings.ALLOW_DIRECT_FALLBACK:
            log.warning("All proxies cooling down; falling back to direct connection")
            return self._direct
        raise HostBlocked("All proxies are cooling down and direct fallback is disabled")

    def penalise(self, proxy: _Proxy) -> None:
        if proxy.url is None:
            return
        proxy.failures += 1
        proxy.cooldown_until = time.time() + settings.PROXY_COOLDOWN_SECONDS * proxy.failures
        log.info("Proxy %s cooling down (failures=%s)", proxy.label, proxy.failures)

    def reward(self, proxy: _Proxy) -> None:
        proxy.failures = max(0, proxy.failures - 1)


@dataclass
class PoliteSession:
    proxies: ProxyPool = field(default_factory=ProxyPool.from_settings)
    max_requests: int = settings.MAX_REQUESTS_PER_RUN
    requests_made: int = 0
    source_limit: int = 0          # 0 = no per-source cap
    source_requests: int = 0
    _last_hit: dict[str, float] = field(default_factory=dict)
    _blocks: dict[str, int] = field(default_factory=dict)
    _robots: dict[str, urllib.robotparser.RobotFileParser | None] = field(default_factory=dict)
    _profile: dict[str, str] = field(default_factory=lambda: random.choice(HEADER_PROFILES))
    _session: requests.Session = field(default_factory=requests.Session)

    # ---- helpers ---------------------------------------------------------------------
    def _rotate_identity(self) -> None:
        self._profile = random.choice(HEADER_PROFILES)
        self._session.cookies.clear()

    def _headers(self, url: str, referer: str | None, extra: dict | None) -> dict:
        parts = urlsplit(url)
        headers = {**COMMON_HEADERS, **self._profile}
        headers["Referer"] = referer or f"{parts.scheme}://{parts.netloc}/"
        if extra:
            headers.update(extra)
        return headers

    def _throttle(self, host: str) -> None:
        wait = random.uniform(settings.MIN_DELAY_SECONDS, settings.MAX_DELAY_SECONDS)
        elapsed = time.time() - self._last_hit.get(host, 0.0)
        if elapsed < wait:
            time.sleep(wait - elapsed)
        self._last_hit[host] = time.time()

    def start_source(self, limit: int) -> None:
        """Give the next source its own share of requests so one board can't starve the others."""
        self.source_limit, self.source_requests = limit, 0

    def _spend(self) -> None:
        if self.requests_made >= self.max_requests:
            raise BudgetExceeded(f"Request budget of {self.max_requests} reached")
        if self.source_limit and self.source_requests >= self.source_limit:
            raise SourceBudgetExceeded(f"Source budget of {self.source_limit} reached")
        self.requests_made += 1
        self.source_requests += 1

    def is_host_blocked(self, host: str) -> bool:
        return self._blocks.get(host, 0) >= settings.HOST_BLOCK_THRESHOLD

    def _record_block(self, host: str, proxy: _Proxy, reason: str) -> None:
        self._blocks[host] = self._blocks.get(host, 0) + 1
        self.proxies.penalise(proxy)
        self._rotate_identity()
        log.warning("Blocked by %s via %s (%s) [%s/%s]", host, proxy.label, reason,
                    self._blocks[host], settings.HOST_BLOCK_THRESHOLD)

    def allowed_by_robots(self, url: str) -> bool:
        if not settings.RESPECT_ROBOTS_TXT:
            return True
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            parser = urllib.robotparser.RobotFileParser()
            try:
                resp = self._raw_get(f"{base}/robots.txt", referer=None, extra=None, count=True)
                if resp.status_code >= 400:
                    parser = None  # no robots.txt -> everything allowed
                else:
                    parser.parse(resp.text.splitlines())
            except (requests.RequestException, HostBlocked):
                parser = None
            self._robots[base] = parser
        parser = self._robots[base]
        return True if parser is None else parser.can_fetch("*", url)

    def _raw_get(self, url: str, referer: str | None, extra: dict | None, count: bool) -> requests.Response:
        host = urlsplit(url).netloc
        if self.is_host_blocked(host):
            raise HostBlocked(f"{host} skipped for this run after repeated blocks")
        if count:
            self._spend()
        self._throttle(host)
        proxy = self.proxies.next()
        proxies = {"http": proxy.url, "https": proxy.url} if proxy.url else None
        try:
            resp = self._session.get(
                url,
                headers=self._headers(url, referer, extra),
                proxies=proxies,
                timeout=settings.REQUEST_TIMEOUT,
                allow_redirects=True,
            )
        except (requests.ConnectionError, requests.Timeout) as exc:
            # Abrupt resets are the most common bot-wall signal (e.g. Akamai on Pnet details)
            self._record_block(host, proxy, type(exc).__name__)
            raise HostBlocked(str(exc)) from exc
        self.proxies.reward(proxy)
        resp._proxy = proxy  # type: ignore[attr-defined]
        return resp

    # ---- public API ------------------------------------------------------------------
    def get(self, url: str, *, referer: str | None = None, headers: dict | None = None,
            check_robots: bool = True) -> requests.Response:
        if check_robots and not self.allowed_by_robots(url):
            raise DisallowedByRobots(url)
        host = urlsplit(url).netloc
        last_exc: Exception | None = None
        for attempt in range(settings.MAX_RETRIES + 1):
            try:
                resp = self._raw_get(url, referer, headers, count=True)
            except HostBlocked as exc:
                last_exc = exc
                if self.is_host_blocked(host):
                    raise
                time.sleep(2 ** attempt * 3)
                continue

            body_head = resp.text[:4000].lower() if "html" in resp.headers.get("Content-Type", "") else ""
            # A non-200 challenge page, or a tiny 200 page that is really just a CAPTCHA wall
            challenged = (
                (resp.status_code != 200 and any(m in body_head for m in CHALLENGE_MARKERS))
                or ("captcha" in body_head and len(resp.text) < 20000)
            )

            if resp.status_code in (403, 429) or challenged:
                self._record_block(host, resp._proxy, f"HTTP {resp.status_code}")  # type: ignore[attr-defined]
                if self.is_host_blocked(host):
                    raise HostBlocked(f"{host} returned {resp.status_code}")
                retry_after = resp.headers.get("Retry-After", "")
                time.sleep(int(retry_after) if retry_after.isdigit() else 2 ** attempt * 5)
                continue
            if resp.status_code >= 500:
                last_exc = requests.HTTPError(f"{resp.status_code} for {url}")
                time.sleep(2 ** attempt * 3)
                continue
            return resp
        raise HostBlocked(f"Giving up on {url}: {last_exc}")
