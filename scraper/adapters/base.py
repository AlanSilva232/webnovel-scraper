from __future__ import annotations

import re
from abc import ABC, abstractmethod
from urllib.parse import urldefrag, urljoin

from bs4 import BeautifulSoup, Tag

from scraper.cleaner import clean_chapter_html
from scraper.http_client import HttpClient
from scraper.models import ChapterContent, ChapterRef, NovelInfo

CHAPTER_NUM_RE = re.compile(
    r"(?:cap[íi]tulo|cap\.?|chapter|ch\.?|ep\.?|epis[óo]dio|#)\s*(\d+(?:\.\d+)?)|^\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)

PT_WORDS = {
    "capítulo", "capitulo", "prólogo", "prologo", "sinopse", "autor",
    "volume", "que", "para", "com", "uma", "não", "nao", "dos", "das", "pelo", "pela",
}
EN_WORDS = {
    "chapter", "prologue", "synopsis", "author", "volume",
    "the", "and", "with", "that", "from", "this", "into", "their", "was", "were",
}


def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def first_text(soup: BeautifulSoup | Tag, selectors: list[str]) -> str:
    for sel in selectors:
        node = soup.select_one(sel)
        if node:
            text = clean_whitespace(node.get_text(" "))
            if text:
                return text
    return ""


def first_attr(
    soup: BeautifulSoup | Tag,
    selectors: list[str],
    attrs: tuple[str, ...] = ("data-src", "data-lazy-src", "data-original", "src", "content", "href"),
) -> str | None:
    for sel in selectors:
        node = soup.select_one(sel)
        if not node:
            continue
        for attr in attrs:
            val = node.get(attr)
            if isinstance(val, str):
                val = val.strip()
                if val and not val.startswith("data:image"):
                    return val
    return None


def detect_language(soup: BeautifulSoup, sample_text: str = "") -> str:
    """Detect whether novel text is Portuguese ('pt') or English ('en')."""
    lower_sample = sample_text.lower()
    words = set(re.findall(r"[a-záàâãéêíóôõúç]+", lower_sample))
    pt_score = len(words & PT_WORDS) + (2 if re.search(r"[ãõçêôáéíóú]", lower_sample) else 0)
    en_score = len(words & EN_WORDS)

    if pt_score > en_score and pt_score >= 2:
        return "pt"
    if en_score > pt_score and en_score >= 2:
        return "en"

    html_tag = soup.find("html")
    if isinstance(html_tag, Tag):
        lang = str(html_tag.get("lang") or "").lower()
        if lang.startswith("pt"):
            return "pt"
        if lang.startswith("en"):
            return "en"

    return "pt" if pt_score >= en_score else "en"


def _extract_chapter_number(title: str) -> float | None:
    m = CHAPTER_NUM_RE.search(title)
    if not m:
        return None
    raw = m.group(1) or m.group(2)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def maybe_reverse_chapters(raw_chapters: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Reverse chapter list if it clearly appears in descending order (newest first)."""
    if len(raw_chapters) < 2:
        return raw_chapters

    nums = [_extract_chapter_number(title) for title, _ in raw_chapters]
    valid = [n for n in nums if n is not None]
    if len(valid) < 2:
        return raw_chapters

    # Compare head vs tail and check local ordering
    desc_pairs = 0
    asc_pairs = 0
    for a, b in zip(valid, valid[1:]):
        if a > b:
            desc_pairs += 1
        elif a < b:
            asc_pairs += 1

    if valid[0] > valid[-1] and desc_pairs > asc_pairs:
        return list(reversed(raw_chapters))
    return raw_chapters


def normalize_chapters(
    raw_links: list[tuple[str, str]],
    base_url: str,
    auto_reverse: bool = True,
) -> list[ChapterRef]:
    """Resolve URLs, deduplicate preserving order, optionally fix reverse order, and index 1..N."""
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for title, href in raw_links:
        if not href:
            continue
        href = href.strip()
        if href.startswith(("#", "javascript:", "mailto:")):
            continue
        full_url, _ = urldefrag(urljoin(base_url, href))
        if full_url in seen:
            continue
        seen.add(full_url)
        clean_title = clean_whitespace(title) or f"Capítulo {len(unique) + 1}"
        unique.append((clean_title, full_url))

    if auto_reverse:
        unique = maybe_reverse_chapters(unique)

    return [
        ChapterRef(index=idx, title=title, url=url)
        for idx, (title, url) in enumerate(unique, start=1)
    ]


def strip_css_hidden_elements(soup: BeautifulSoup, container: Tag) -> None:
    """Remove elements hidden via inline <style> rules (e.g. RoyalRoad anti-scrape notices)."""
    hidden_classes: set[str] = set()
    for style_tag in soup.find_all("style"):
        css = style_tag.string or ""
        for match in re.finditer(r"\.([a-zA-Z0-9_-]+)\s*\{[^}]*display\s*:\s*none", css, re.I):
            hidden_classes.add(match.group(1))
    if not hidden_classes:
        return
    for el in list(container.find_all(True)):
        if el.attrs is None:
            continue
        classes = el.get("class") or []
        if any(c in hidden_classes for c in classes):
            el.decompose()


class BaseAdapter(ABC):
    name: str = "base"

    @abstractmethod
    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        """Return True if this adapter knows how to scrape the given page."""

    @abstractmethod
    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        """Extract metadata and the ordered list of chapters."""

    @abstractmethod
    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        """Locate the HTML element containing the chapter text."""

    def extract_chapter_title(self, soup: BeautifulSoup, fallback: str) -> str:
        title = first_text(
            soup,
            [
                "h1.entry-title",
                "h1.chapter-title",
                "h2.chapter-title",
                ".chr-title",
                ".chapter-title",
                "h1",
            ],
        )
        return title or fallback

    def get_chapter(self, chapter: ChapterRef, http: HttpClient) -> ChapterContent:
        raw_html = http.get(chapter.url)
        soup = make_soup(raw_html)
        title = self.extract_chapter_title(soup, chapter.title)
        container = self.extract_chapter_container(soup)
        if container is None:
            return ChapterContent(
                index=chapter.index,
                title=title,
                url=chapter.url,
                html_body="",
            )
        strip_css_hidden_elements(soup, container)
        cleaned = clean_chapter_html(container, chapter_title=title)
        return ChapterContent(
            index=chapter.index,
            title=title,
            url=chapter.url,
            html_body=cleaned,
        )
