from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlparse

import certifi
import requests

try:
    from curl_cffi import requests as cffi_requests

    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False


def _ascii_ca_bundle() -> str:
    """Return an ASCII-safe CA bundle path (libcurl on Windows fails on accented paths like 'Área de Trabalho')."""
    src = certifi.where()
    try:
        src.encode("ascii")
        return src
    except UnicodeEncodeError:
        dest = os.path.join(tempfile.gettempdir(), "webnovel_cacert.pem")
        try:
            if not os.path.exists(dest) or os.path.getsize(dest) != os.path.getsize(src):
                shutil.copyfile(src, dest)
            return dest
        except OSError:
            return src


class FetchError(Exception):
    """Raised when a page cannot be fetched."""


class BlockedError(FetchError):
    """Raised when a site blocks automated requests (e.g. Cloudflare/CAPTCHA)."""


DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-browser-verification",
    "challenges.cloudflare.com",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "g-recaptcha",
    "h-captcha",
    "turnstile",
)


def _looks_like_challenge(status_code: int, text: str) -> bool:
    # HTTP 429 is rate-limiting and should always be handled via adaptive backoff/retries,
    # even when the error page is served by Cloudflare.
    if status_code not in (403, 503):
        return False
    lower = text[:8000].lower()
    return any(marker in lower for marker in CHALLENGE_MARKERS)


class AdaptivePacer:
    """Thread-safe adaptive rate limiter: stays fast at base_delay, backs off on 429/403, recovers quickly."""

    def __init__(
        self,
        base_delay: float = 0.5,
        max_delay: float = 30.0,
        recovery_streak: int = 2,
    ) -> None:
        self.base_delay = max(0.0, float(base_delay))
        self.max_delay = max(self.base_delay, float(max_delay))
        self.recovery_streak = max(1, int(recovery_streak))
        self.current_delay = self.base_delay
        self._success_streak = 0
        self._next_allowed_at = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def parse_retry_after(value: Any) -> float | None:
        if value is None:
            return None
        raw = str(value).strip()
        if not raw:
            return None
        try:
            secs = float(raw)
            return secs if secs > 0 else None
        except ValueError:
            return None

    def wait(self, sleep_fn=None) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self.current_delay
            if delay <= 0 and self._next_allowed_at <= now:
                return
            scheduled = max(now, self._next_allowed_at)
            wait_for = scheduled - now
            self._next_allowed_at = scheduled + delay

        if wait_for > 0:
            (sleep_fn or time.sleep)(wait_for)

    def on_success(self) -> None:
        with self._lock:
            if self.current_delay <= self.base_delay:
                self._success_streak = 0
                return
            self._success_streak += 1
            # Recover quickly from large spikes (> 4s), then steadily every recovery_streak successes
            if self.current_delay > 4.0 or self._success_streak >= self.recovery_streak:
                self._success_streak = 0
                next_delay = max(self.base_delay, self.current_delay * 0.5)
                if next_delay - self.base_delay < 0.05:
                    next_delay = self.base_delay
                self.current_delay = next_delay

    def on_rate_limit(self, retry_after: Any = None) -> float:
        with self._lock:
            self._success_streak = 0
            doubled = max(self.current_delay * 2.0, self.base_delay * 2.0, 1.0)
            next_delay = min(self.max_delay, doubled)
            ra = self.parse_retry_after(retry_after)
            if ra is not None:
                next_delay = min(self.max_delay, max(next_delay, ra))
            self.current_delay = next_delay
            # Coordinate cooldown across all worker threads so siblings don't burst during backoff
            self._next_allowed_at = max(self._next_allowed_at, time.monotonic() + next_delay)
            return next_delay


class HttpClient:
    """Thread-safe HTTP client with browser-like TLS fingerprint (curl_cffi) and adaptive retries."""

    def __init__(
        self,
        delay: float = 0.5,
        timeout: int = 25,
        max_retries: int = 3,
        max_delay: float = 30.0,
        _session: Any = None,
        _sleep_fn=None,
    ) -> None:
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.max_retries = max_retries
        self._pacer = AdaptivePacer(base_delay=self.delay, max_delay=max_delay)
        self._sleep = _sleep_fn or time.sleep

        self._ca_bundle = _ascii_ca_bundle()
        self._injected_session = _session
        self._use_cffi = HAS_CURL_CFFI if _session is None else False
        self._local = threading.local()
        self._sessions: list[Any] = []
        self._sessions_lock = threading.Lock()

    def _get_session(self) -> Any:
        if self._injected_session is not None:
            return self._injected_session
        sess = getattr(self._local, "session", None)
        if sess is None:
            if self._use_cffi:
                sess = cffi_requests.Session(impersonate="chrome")
            else:
                sess = requests.Session()
                sess.headers.update(DEFAULT_HEADERS)
            self._local.session = sess
            with self._sessions_lock:
                self._sessions.append(sess)
        return sess

    @property
    def current_delay(self) -> float:
        return self._pacer.current_delay

    def _throttle(self) -> None:
        self._pacer.wait(self._sleep)

    def _request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | str | None = None,
        expect_bytes: bool = False,
    ) -> Any:
        merged_headers = dict(DEFAULT_HEADERS)
        parsed = urlparse(url)
        merged_headers.setdefault("Referer", f"{parsed.scheme}://{parsed.netloc}/")
        if headers:
            merged_headers.update(headers)

        max_attempts = max(self.max_retries, 5)
        last_err: Exception | None = None
        skip_throttle = False
        for attempt in range(1, max_attempts + 1):
            if not skip_throttle:
                self._throttle()
            skip_throttle = False
            try:
                resp = self._get_session().request(
                    method=method,
                    url=url,
                    headers=merged_headers,
                    params=params,
                    data=data,
                    timeout=self.timeout,
                    allow_redirects=True,
                    verify=self._ca_bundle,
                )
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    self._sleep(min(2.0 * attempt, 6.0))
                    skip_throttle = True
                    continue
                raise FetchError(f"Erro de conexão ao acessar {url}: {exc}") from exc

            status = resp.status_code

            if expect_bytes:
                if status == 200:
                    self._pacer.on_success()
                    return resp.content, resp.headers.get("Content-Type", "")
                if status == 429 and attempt < max_attempts:
                    wait = self._pacer.on_rate_limit(resp.headers.get("Retry-After"))
                    self._sleep(wait)
                    skip_throttle = True
                    continue
                if status in (403, 500, 502, 503, 504) and attempt < self.max_retries:
                    if status == 403:
                        wait = self._pacer.on_rate_limit(resp.headers.get("Retry-After"))
                    else:
                        wait = min(2.0 * attempt, 8.0)
                    self._sleep(wait)
                    skip_throttle = True
                    continue
                raise FetchError(f"HTTP {status} ao baixar mídia de {url}")

            # Decode HTML safely
            text = resp.text
            if _looks_like_challenge(status, text):
                raise BlockedError(
                    f"O site {parsed.netloc} bloqueou o acesso automático "
                    f"(proteção anti-bot/Cloudflare, HTTP {status})."
                )

            if status == 200:
                self._pacer.on_success()
                return text

            if status == 429 and attempt < max_attempts:
                wait = self._pacer.on_rate_limit(resp.headers.get("Retry-After"))
                self._sleep(wait)
                skip_throttle = True
                continue

            if status == 403 and attempt < self.max_retries:
                wait = self._pacer.on_rate_limit(resp.headers.get("Retry-After"))
                self._sleep(wait)
                skip_throttle = True
                continue

            if status in (500, 502, 503, 504) and attempt < self.max_retries:
                self._sleep(min(2.0 * attempt, 12.0))
                skip_throttle = True
                continue

            raise FetchError(f"HTTP {status} ao acessar {url}")

        raise FetchError(f"Falha ao acessar {url}: {last_err}")

    def get(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> str:
        return self._request("GET", url, headers=headers, params=params)

    def post(
        self,
        url: str,
        data: dict[str, Any] | str | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        return self._request("POST", url, data=data, headers=headers)

    def get_bytes(self, url: str, headers: dict[str, str] | None = None) -> tuple[bytes, str]:
        return self._request("GET", url, headers=headers, expect_bytes=True)

    def close(self) -> None:
        if self._injected_session is not None:
            try:
                self._injected_session.close()
            except Exception:
                pass
        with self._sessions_lock:
            for sess in self._sessions:
                try:
                    sess.close()
                except Exception:
                    pass
            self._sessions.clear()
