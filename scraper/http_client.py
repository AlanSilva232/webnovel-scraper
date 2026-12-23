from __future__ import annotations

import os
import shutil
import tempfile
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
    if status_code not in (403, 429, 503):
        return False
    lower = text[:8000].lower()
    return any(marker in lower for marker in CHALLENGE_MARKERS)


class HttpClient:
    """HTTP client with browser-like TLS fingerprint (curl_cffi) and retries."""

    def __init__(
        self,
        delay: float = 0.5,
        timeout: int = 25,
        max_retries: int = 3,
    ) -> None:
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.max_retries = max_retries
        self._last_request_at = 0.0

        self._ca_bundle = _ascii_ca_bundle()
        self._use_cffi = HAS_CURL_CFFI
        if self._use_cffi:
            self._session: Any = cffi_requests.Session(impersonate="chrome")
        else:
            self._session = requests.Session()
            self._session.headers.update(DEFAULT_HEADERS)

    def _throttle(self) -> None:
        if self.delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request_at = time.monotonic()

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

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            try:
                resp = self._session.request(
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
                    time.sleep(min(2.0 * attempt, 6.0))
                    continue
                raise FetchError(f"Erro de conexão ao acessar {url}: {exc}") from exc

            status = resp.status_code

            if expect_bytes:
                if status == 200:
                    return resp.content, resp.headers.get("Content-Type", "")
                if status in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(min(2.0 * attempt, 8.0))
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
                return text

            if status in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else 2.0 * attempt
                time.sleep(min(wait, 12.0))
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
        try:
            self._session.close()
        except Exception:
            pass
