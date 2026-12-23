from __future__ import annotations

import html
import os
import re
import threading
import time
from abc import ABC, abstractmethod
from typing import Callable

import requests
from bs4 import BeautifulSoup, Tag

from scraper.http_client import AdaptivePacer
from scraper.models import ChapterContent


class TranslationError(Exception):
    """Raised when translation fails."""


class _RateLimitError(RuntimeError):
    """Internal rate-limit signal carrying optional Retry-After header."""

    def __init__(self, message: str, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _clean_line(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _single_inline_wrapper(tag: Tag) -> str | None:
    """Return 'em' or 'strong' if the entire block's text is wrapped in that single inline tag."""
    non_empty = [c for c in tag.children if str(c).strip()]
    if len(non_empty) == 1 and isinstance(non_empty[0], Tag):
        name = non_empty[0].name.lower()
        if name in ("em", "i"):
            return "em"
        if name in ("strong", "b"):
            return "strong"
    return None


class BaseTranslator(ABC):
    engine_name: str = "base"

    @abstractmethod
    def translate_text(self, text: str) -> str:
        """Translate a plain text string into PT-BR."""

    @abstractmethod
    def translate_html(self, html_body: str) -> str:
        """Translate chapter HTML into PT-BR preserving book structure."""

    def translate_chapter(self, chapter: ChapterContent) -> ChapterContent:
        translated_title = self.translate_text(chapter.title) if chapter.title else chapter.title
        translated_body = self.translate_html(chapter.html_body) if chapter.html_body else ""
        return ChapterContent(
            index=chapter.index,
            title=translated_title or chapter.title,
            url=chapter.url,
            html_body=translated_body,
        )


class GoogleWebTranslator(BaseTranslator):
    """Free Google Translate engine using multi-paragraph JSON POST (no API key required)."""

    engine_name = "google"
    CLIENTS5_URL = "https://clients5.google.com/translate_a/t"
    GTX_URL = "https://translate.googleapis.com/translate_a/single"

    def __init__(
        self,
        source: str = "auto",
        target: str = "pt",
        max_batch_chars: int = 4800,
        max_batch_items: int = 60,
        delay: float = 0.5,
        max_delay: float = 30.0,
        max_retries: int = 4,
        timeout: int = 30,
        _backend: Callable[[str], str] | None = None,
        _batch_backend: Callable[[list[str]], list[str]] | None = None,
        _session: requests.Session | None = None,
        _sleep_fn=None,
    ) -> None:
        self.source = source
        self.target = target
        self.max_batch_chars = max_batch_chars
        self.max_batch_items = max_batch_items
        self.delay = max(0.0, delay)
        self.max_retries = max_retries
        self.timeout = timeout
        self._pacer = AdaptivePacer(base_delay=self.delay, max_delay=max_delay)
        self._sleep = _sleep_fn or time.sleep
        self._injected_session = _session
        self._local = threading.local()
        self._single_backend = _backend
        self._batch_backend = _batch_backend

    def _get_session(self) -> requests.Session:
        if self._injected_session is not None:
            return self._injected_session
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    )
                }
            )
            self._local.session = sess
        return sess

    @property
    def current_delay(self) -> float:
        return self._pacer.current_delay

    def _throttle(self) -> None:
        self._pacer.wait(self._sleep)

    def _post_clients5_batch(self, texts: list[str]) -> list[str]:
        """Translate a list of paragraphs in ONE POST with exact 1-to-1 JSON alignment."""
        resp = self._get_session().post(
            self.CLIENTS5_URL,
            params={
                "client": "dict-chrome-ex",
                "sl": self.source,
                "tl": self.target,
            },
            data=[("q", t) for t in texts],
            timeout=self.timeout,
        )
        if resp.status_code in (429, 403):
            ra = resp.headers.get("Retry-After") if hasattr(resp, "headers") and resp.headers else None
            raise _RateLimitError(f"HTTP {resp.status_code} rate limit", retry_after=ra)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        if not isinstance(data, list) or len(data) != len(texts):
            raise RuntimeError(f"Resposta desalinhada do tradutor (esperado {len(texts)}, recebido {type(data).__name__})")

        out: list[str] = []
        for item in data:
            if isinstance(item, list) and item:
                out.append(str(item[0]))
            elif isinstance(item, str):
                out.append(item)
            else:
                out.append("")
        return out

    def _post_gtx_joined(self, texts: list[str]) -> list[str]:
        """Fallback endpoint if clients5 fails."""
        joined = "\n\n".join(texts)
        resp = self._get_session().post(
            self.GTX_URL,
            params={
                "client": "gtx",
                "sl": self.source,
                "tl": self.target,
                "dt": "t",
            },
            data={"q": joined},
            timeout=self.timeout,
        )
        if resp.status_code in (429, 403):
            ra = resp.headers.get("Retry-After") if hasattr(resp, "headers") and resp.headers else None
            raise _RateLimitError(f"HTTP {resp.status_code} rate limit", retry_after=ra)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        parts = [seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0]]
        translated_joined = "".join(parts)
        if len(texts) == 1:
            return [translated_joined.strip()]

        split = [p.strip() for p in re.split(r"\n{2,}", translated_joined.strip()) if p.strip()]
        if len(split) == len(texts):
            return split
        split_single = [p.strip() for p in translated_joined.splitlines() if p.strip()]
        if len(split_single) == len(texts):
            return split_single
        raise RuntimeError("Fallback GTX retornou quantidade de parágrafos diferente")

    def _translate_batch_request(self, texts: list[str]) -> list[str]:
        if not texts:
            return []

        if self._batch_backend is not None:
            return self._batch_backend(texts)

        if self._single_backend is not None:
            joined = "\n\n".join(texts)
            translated = self._single_backend(joined)
            if len(texts) == 1:
                return [translated.strip()]
            parts = [p.strip() for p in re.split(r"\n{2,}", translated.strip()) if p.strip()]
            if len(parts) == len(texts):
                return parts
            parts_single = [p.strip() for p in translated.splitlines() if p.strip()]
            if len(parts_single) == len(texts):
                return parts_single
            mid = len(texts) // 2
            return self._translate_batch_request(texts[:mid]) + self._translate_batch_request(texts[mid:])

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            try:
                res = self._post_clients5_batch(texts)
                self._pacer.on_success()
                return res
            except Exception as exc:
                last_err = exc
                retry_after = getattr(exc, "retry_after", None)
                # Try GTX fallback once before waiting on retry
                try:
                    res = self._post_gtx_joined(texts)
                    self._pacer.on_success()
                    return res
                except Exception as fb_exc:
                    if retry_after is None:
                        retry_after = getattr(fb_exc, "retry_after", None)

                if attempt < self.max_retries:
                    is_rate_limit = (
                        isinstance(exc, _RateLimitError)
                        or "429" in str(exc)
                        or "403" in str(exc)
                        or "too many" in str(exc).lower()
                        or "rate limit" in str(exc).lower()
                    )
                    if is_rate_limit:
                        wait = self._pacer.on_rate_limit(retry_after)
                    else:
                        wait = min(2.0 * attempt, 8.0)
                    self._sleep(wait)
                    continue

        raise TranslationError(f"Erro no Google Tradutor: {last_err}")

    def translate_text(self, text: str) -> str:
        text = text.strip()
        if not text:
            return ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return ""
        translated = self.translate_many(lines)
        return "\n".join(translated)

    def translate_many(self, segments: list[str]) -> list[str]:
        """Translate a list of strings in batched POST calls (1-3 requests per chapter)."""
        if not segments:
            return []

        results: list[str] = [""] * len(segments)
        batch_indices: list[int] = []
        batch_texts: list[str] = []
        batch_len = 0

        def flush_batch() -> None:
            nonlocal batch_indices, batch_texts, batch_len
            if not batch_texts:
                return
            translated_chunk = self._translate_batch_request(batch_texts)
            for idx, tr in zip(batch_indices, translated_chunk):
                results[idx] = tr
            batch_indices = []
            batch_texts = []
            batch_len = 0

        for idx, raw in enumerate(segments):
            clean = _clean_line(raw)
            if not clean:
                results[idx] = ""
                continue
            if len(clean) > self.max_batch_chars:
                flush_batch()
                sentences = re.split(r"(?<=[.!?])\s+", clean)
                translated_sentences = (
                    self.translate_many(sentences)
                    if len(sentences) > 1
                    else self._translate_batch_request([clean[: self.max_batch_chars]])
                )
                results[idx] = " ".join(translated_sentences)
                continue

            would_exceed_chars = batch_texts and (batch_len + len(clean) > self.max_batch_chars)
            would_exceed_items = len(batch_texts) >= self.max_batch_items
            if would_exceed_chars or would_exceed_items:
                flush_batch()

            batch_indices.append(idx)
            batch_texts.append(clean)
            batch_len += len(clean)

        flush_batch()
        return results

    def _parse_html_slots(
        self, html_body: str
    ) -> tuple[list[tuple[str, object, str | None]], list[str]]:
        soup = BeautifulSoup(html_body, "lxml")
        root = soup.body if soup.body else soup

        slots: list[tuple[str, object, str | None]] = []
        texts: list[str] = []

        def register_text(text: str) -> int:
            idx = len(texts)
            texts.append(text)
            return idx

        def parse_node(node: Tag) -> None:
            name = node.name.lower()
            if name == "hr":
                slots.append(("hr", None, None))
            elif name == "p":
                txt = _clean_line(node.get_text(" "))
                if txt:
                    wrap = _single_inline_wrapper(node)
                    slots.append(("p", register_text(txt), wrap))
            elif name in ("h1", "h2", "h3", "h4"):
                txt = _clean_line(node.get_text(" "))
                if txt:
                    slots.append((name, register_text(txt), None))
            elif name == "blockquote":
                txt = _clean_line(node.get_text(" "))
                if txt:
                    slots.append(("blockquote", register_text(txt), None))
            elif name in ("ul", "ol"):
                item_indices = []
                for li in node.find_all("li", recursive=False):
                    txt = _clean_line(li.get_text(" "))
                    if txt:
                        item_indices.append(register_text(txt))
                if item_indices:
                    slots.append((name, item_indices, None))
            elif name == "table":
                rows_spec = []
                for tr in node.find_all("tr"):
                    cells_spec = []
                    for cell in tr.find_all(["th", "td"], recursive=False):
                        txt = _clean_line(cell.get_text(" "))
                        cells_spec.append((cell.name.lower(), register_text(txt) if txt else None))
                    if cells_spec:
                        rows_spec.append(cells_spec)
                if rows_spec:
                    slots.append(("table", rows_spec, None))
            else:
                txt = _clean_line(node.get_text(" "))
                if txt:
                    slots.append(("p", register_text(txt), None))

        for child in root.children:
            if isinstance(child, Tag):
                parse_node(child)

        return slots, texts

    @staticmethod
    def _rebuild_html(
        slots: list[tuple[str, object, str | None]], translated: list[str]
    ) -> str:
        out_blocks: list[str] = []
        for kind, payload, extra in slots:
            if kind == "hr":
                out_blocks.append("<hr/>")
            elif kind == "p":
                tr = html.escape(translated[int(payload)])  # type: ignore[arg-type]
                if extra in ("em", "strong"):
                    out_blocks.append(f"<p><{extra}>{tr}</{extra}></p>")
                else:
                    out_blocks.append(f"<p>{tr}</p>")
            elif kind in ("h1", "h2", "h3", "h4"):
                tr = html.escape(translated[int(payload)])  # type: ignore[arg-type]
                out_blocks.append(f"<{kind}>{tr}</{kind}>")
            elif kind == "blockquote":
                tr = html.escape(translated[int(payload)])  # type: ignore[arg-type]
                out_blocks.append(f"<blockquote><p>{tr}</p></blockquote>")
            elif kind in ("ul", "ol"):
                lis = "".join(f"<li>{html.escape(translated[i])}</li>" for i in payload)  # type: ignore[union-attr]
                out_blocks.append(f"<{kind}>{lis}</{kind}>")
            elif kind == "table":
                trs = []
                for row in payload:  # type: ignore[union-attr]
                    tds = []
                    for cell_tag, idx in row:
                        val = html.escape(translated[idx]) if idx is not None else ""
                        tds.append(f"<{cell_tag}>{val}</{cell_tag}>")
                    trs.append(f"<tr>{''.join(tds)}</tr>")
                out_blocks.append(f"<table>{''.join(trs)}</table>")

        return "\n".join(out_blocks)

    def translate_html(self, html_body: str) -> str:
        if not html_body.strip():
            return ""
        slots, texts = self._parse_html_slots(html_body)
        translated = self.translate_many(texts)
        return self._rebuild_html(slots, translated)

    def translate_chapter(self, chapter: ChapterContent) -> ChapterContent:
        """Translate title and all chapter paragraphs together in minimal batched requests."""
        if not chapter.html_body.strip():
            title = self.translate_text(chapter.title) if chapter.title else chapter.title
            return ChapterContent(index=chapter.index, title=title, url=chapter.url, html_body="")

        slots, body_texts = self._parse_html_slots(chapter.html_body)
        if chapter.title:
            all_translated = self.translate_many([chapter.title, *body_texts])
            translated_title = all_translated[0] or chapter.title
            translated_body = self._rebuild_html(slots, all_translated[1:])
        else:
            translated_title = chapter.title
            translated_body = self._rebuild_html(slots, self.translate_many(body_texts))

        return ChapterContent(
            index=chapter.index,
            title=translated_title,
            url=chapter.url,
            html_body=translated_body,
        )


class GeminiTranslator(BaseTranslator):
    """Literary-quality translator using Google Gemini REST API."""

    engine_name = "gemini"

    SYSTEM_INSTRUCTION = (
        "Você é um tradutor literário profissional especializado em webnovels e ficção fantástica. "
        "Traduza o conteúdo fornecido para português do Brasil (PT-BR) natural, fluido e fiel ao tom original. "
        "Preserve nomes próprios, termos de sistema/cultivo quando apropriado e toda a formatação HTML "
        "(<p>, <em>, <strong>, <blockquote>, <hr/>, <table>, <h3>, <ul>, <ol>, <li>). "
        "Retorne APENAS a tradução pronta, sem explicações, notas ou blocos markdown (```)."
    )

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-2.5-flash",
        max_chunk_chars: int = 7000,
        delay: float = 0.5,
        max_delay: float = 30.0,
        max_retries: int = 3,
        timeout: int = 90,
        _session: requests.Session | None = None,
        _sleep_fn=None,
    ) -> None:
        self.api_key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        if not self.api_key:
            raise TranslationError(
                "Chave da API do Gemini não informada. "
                "Defina a variável de ambiente GEMINI_API_KEY ou passe --gemini-key SUA_CHAVE."
            )
        self.model = model
        self.max_chunk_chars = max_chunk_chars
        self.delay = max(0.0, delay)
        self.max_retries = max_retries
        self.timeout = timeout
        self._injected_session = _session
        self._local = threading.local()
        self._pacer = AdaptivePacer(base_delay=self.delay, max_delay=max_delay)
        self._sleep = _sleep_fn or time.sleep

    def _get_session(self) -> requests.Session:
        if self._injected_session is not None:
            return self._injected_session
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._local.session = sess
        return sess

    @property
    def current_delay(self) -> float:
        return self._pacer.current_delay

    def _throttle(self) -> None:
        self._pacer.wait(self._sleep)

    def _redact_secret(self, text: str) -> str:
        if self.api_key and self.api_key in text:
            return text.replace(self.api_key, "[REDACTED]")
        return text

    def _generate(self, prompt: str) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        headers = {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "systemInstruction": {"parts": [{"text": self.SYSTEM_INSTRUCTION}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3},
        }

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            try:
                resp = self._get_session().post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout,
                )
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    self._sleep(min(2.0 * attempt, 10.0))
                    continue
                safe_msg = self._redact_secret(str(exc))
                raise TranslationError(f"Erro de conexão com Gemini API: {safe_msg}") from None

            if resp.status_code == 200:
                self._pacer.on_success()
                data = resp.json()
                try:
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
                    return self._strip_fences(text).strip()
                except (KeyError, IndexError, TypeError) as exc:
                    safe_data = self._redact_secret(str(data))
                    raise TranslationError(f"Resposta inesperada do Gemini: {safe_data}") from None

            if resp.status_code in (429, 403) and attempt < self.max_retries:
                ra = resp.headers.get("Retry-After") if hasattr(resp, "headers") and resp.headers else None
                wait = self._pacer.on_rate_limit(ra)
                self._sleep(wait)
                continue

            if resp.status_code in (500, 502, 503, 504) and attempt < self.max_retries:
                self._sleep(min(3.0 * attempt, 15.0))
                continue

            safe_body = self._redact_secret(resp.text[:300])
            raise TranslationError(f"Gemini API retornou HTTP {resp.status_code}: {safe_body}")

        safe_last = self._redact_secret(str(last_err))
        raise TranslationError(f"Falha ao traduzir com Gemini: {safe_last}")

    @staticmethod
    def _strip_fences(text: str) -> str:
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text

    def translate_text(self, text: str) -> str:
        text = text.strip()
        if not text:
            return ""
        return self._generate(f"Traduza para PT-BR:\n\n{text}")

    def translate_html(self, html_body: str) -> str:
        if not html_body.strip():
            return ""

        soup = BeautifulSoup(html_body, "lxml")
        root = soup.body if soup.body else soup
        blocks = [str(ch) for ch in root.children if isinstance(ch, Tag)]
        if not blocks:
            return f"<p>{html.escape(self.translate_text(html_body))}</p>"

        chunks: list[str] = []
        current: list[str] = []
        current_len = 0
        for blk in blocks:
            if current and current_len + len(blk) > self.max_chunk_chars:
                chunks.append("\n".join(current))
                current = [blk]
                current_len = len(blk)
            else:
                current.append(blk)
                current_len += len(blk)
        if current:
            chunks.append("\n".join(current))

        translated_chunks = [
            self._generate(f"Traduza o HTML abaixo para PT-BR mantendo as tags:\n\n{chunk}")
            for chunk in chunks
        ]
        return "\n".join(translated_chunks)


def create_translator(
    engine: str = "google",
    gemini_api_key: str | None = None,
    gemini_model: str = "gemini-2.5-flash",
    delay: float = 0.5,
) -> BaseTranslator:
    engine_norm = (engine or "google").strip().lower()
    if engine_norm == "google":
        return GoogleWebTranslator(delay=delay)
    if engine_norm == "gemini":
        return GeminiTranslator(api_key=gemini_api_key, model=gemini_model, delay=delay)
    raise TranslationError(f"Motor de tradução desconhecido: {engine!r}. Use 'google' ou 'gemini'.")
