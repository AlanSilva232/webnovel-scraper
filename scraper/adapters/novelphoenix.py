from __future__ import annotations

import re
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from scraper.adapters.base import (
    BaseAdapter,
    clean_whitespace,
    first_attr,
    first_text,
)
from scraper.adapters.generic import GenericAdapter
from scraper.http_client import HttpClient
from scraper.models import ChapterRef, NovelInfo

NOVEL_PATH_RE = re.compile(r"^/novel/([^/?#]+)", re.IGNORECASE)
SITE_SUFFIX_RE = re.compile(r"\s*[-|–—]\s*Novel\s*Phoenix\s*$", re.IGNORECASE)

TOTAL_CHAPTERS_PATTERNS = (
    re.compile(r"\b(\d{1,5})\s+(?:chapters|cap[íi]tulos)\b", re.IGNORECASE),
    re.compile(r"(?:total\s+chapters|chapters|cap[íi]tulos)\s*[:\-]\s*(\d{1,5})\b", re.IGNORECASE),
    re.compile(
        r"(?:latest|last|[úu]ltimo(?:\s+cap[íi]tulo)?)\s*[:\-]?\s*chapter\s+(\d{1,5})\b",
        re.IGNORECASE,
    ),
)

CHAPTER_HEADING_WITH_SUBTITLE_RE = re.compile(r"^Chapter\s+\d+\s*[:\-–—]\s*\S+", re.IGNORECASE)
CHAPTER_HEADING_BARE_RE = re.compile(r"^Chapter\s+\d+\b", re.IGNORECASE)
DUPLICATE_CHAPTER_PREFIX_RE = re.compile(
    r"^(Chapter\s+(\d+))\s*[-–—:|]\s*Chapter\s+\2\b(.*)$",
    re.IGNORECASE,
)

CHAPTER_BODY_SELECTORS = (
    "#chapter-content",
    ".chapter-content",
    "#chapter-container",
    ".chapter-body",
    ".reading-content",
    "#chr-content",
    ".text-content",
    "article .content",
    "article",
)


class NovelPhoenixAdapter(BaseAdapter):
    """Dedicated adapter for Novel Phoenix (novelphoenix.com)."""

    name = "novelphoenix"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        host = urlparse(url).netloc.lower().split(":")[0]
        return host == "novelphoenix.com" or host.endswith(".novelphoenix.com")

    @staticmethod
    def _extract_slug(url: str) -> str | None:
        match = NOVEL_PATH_RE.match(urlparse(url).path)
        return match.group(1) if match else None

    @staticmethod
    def _is_generic_chapter_title(title: str, num: int) -> bool:
        norm = clean_whitespace(title).lower()
        return not norm or norm in {f"chapter {num}", f"ch {num}", f"ch. {num}", str(num)}

    def _collect_real_chapter_links(
        self, url: str, soup: BeautifulSoup, slug: str
    ) -> dict[int, tuple[str, str]]:
        chapter_re = re.compile(rf"^/novel/{re.escape(slug)}/chapter-(\d+)/?$", re.IGNORECASE)
        by_num: dict[int, tuple[str, str]] = {}

        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if not href or href.startswith(("#", "javascript:", "mailto:")):
                continue
            full_url, _ = urldefrag(urljoin(url, href))
            parsed = urlparse(full_url)
            host = parsed.netloc.lower().split(":")[0]
            if not (host == "novelphoenix.com" or host.endswith(".novelphoenix.com")):
                continue

            match = chapter_re.match(parsed.path)
            if not match:
                continue
            num = int(match.group(1))
            if num < 1:
                continue

            label = clean_whitespace(a.get_text(" ")) or clean_whitespace(str(a.get("title") or ""))
            clean_label = label or f"Chapter {num}"

            if num not in by_num:
                by_num[num] = (clean_label, full_url)
            else:
                prev_label, _ = by_num[num]
                if self._is_generic_chapter_title(prev_label, num) and not self._is_generic_chapter_title(
                    clean_label, num
                ):
                    by_num[num] = (clean_label, full_url)

        return by_num

    @staticmethod
    def _detect_expected_total(soup: BeautifulSoup, by_num: dict[int, tuple[str, str]]) -> int:
        candidates: list[int] = []
        if by_num:
            candidates.append(max(by_num.keys()))

        page_text = soup.get_text(" ", strip=True)
        for pattern in TOTAL_CHAPTERS_PATTERNS:
            for match in pattern.finditer(page_text):
                val = int(match.group(1))
                if 1 <= val <= 50000:
                    candidates.append(val)

        return max(candidates) if candidates else 0

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        raw_title = (
            first_text(soup, ["h1.novel-title", "h1.entry-title", "h1.title", ".novel-info h1", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or clean_whitespace(soup.title.string if soup.title and soup.title.string else "")
            or "Novel"
        )
        title = SITE_SUFFIX_RE.sub("", raw_title).strip() or "Novel"

        author = (
            first_text(
                soup,
                [
                    '[itemprop="author"]',
                    ".author a",
                    ".author-name",
                    'a[href*="/author/"]',
                    ".author",
                ],
            )
            or first_attr(soup, ['meta[name="author"]'], ("content",))
            or "Unknown"
        )
        author = re.sub(r"^(?:author|by)\s*[:\-]\s*", "", author, flags=re.IGNORECASE).strip() or "Unknown"

        description = (
            first_text(
                soup,
                [
                    ".summary .content",
                    ".summary",
                    ".synopsis",
                    ".novel-description",
                    ".description",
                    "#synopsis",
                ],
            )
            or first_attr(soup, ['meta[property="og:description"]', 'meta[name="description"]'], ("content",))
            or ""
        )

        cover_url = first_attr(
            soup,
            [
                ".novel-cover img",
                ".cover img",
                ".book-cover img",
                ".thumb img",
                'meta[property="og:image"]',
            ],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        slug = self._extract_slug(url)
        chapters: list[ChapterRef] = []

        if slug:
            parsed = urlparse(url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            by_num = self._collect_real_chapter_links(url, soup, slug)
            expected_total = self._detect_expected_total(soup, by_num)

            if expected_total > 0 and len(by_num) < expected_total:
                for n in range(1, expected_total + 1):
                    if n not in by_num:
                        by_num[n] = (f"Chapter {n}", f"{origin}/novel/{slug}/chapter-{n}")

            for idx, num in enumerate(sorted(by_num.keys()), start=1):
                ch_title, ch_url = by_num[num]
                chapters.append(ChapterRef(index=idx, title=ch_title, url=ch_url))

        return NovelInfo(
            url=url,
            title=title,
            author=author,
            description=description,
            cover_url=cover_url,
            language="en",
            source=self.name,
            chapters=chapters,
        )

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        for sel in CHAPTER_BODY_SELECTORS:
            node = soup.select_one(sel)
            if node and len(clean_whitespace(node.get_text(" "))) >= 120:
                return node
        return GenericAdapter.score_content_container(soup)

    @staticmethod
    def _dedupe_chapter_prefix(title: str) -> str:
        cleaned = clean_whitespace(title)
        match = DUPLICATE_CHAPTER_PREFIX_RE.match(cleaned)
        if match:
            rest = match.group(3).strip()
            return f"{match.group(1)}{rest}" if rest.startswith(":") else clean_whitespace(f"{match.group(1)} {rest}")
        return cleaned

    @staticmethod
    def _find_novel_name_on_chapter_page(soup: BeautifulSoup) -> str:
        for a in soup.select('a[href*="/novel/"]'):
            href = str(a.get("href") or "")
            path = urlparse(href).path.rstrip("/")
            if NOVEL_PATH_RE.match(path) and "/chapter-" not in path.lower():
                txt = clean_whitespace(a.get_text(" "))
                if txt and len(txt) >= 2:
                    return txt
        return first_text(soup, [".novel-title", ".breadcrumb a[href*='/novel/']"])

    def extract_chapter_title(self, soup: BeautifulSoup, fallback: str) -> str:
        # 1. Prefer a "Chapter N: ..." heading inside the chapter body or chapter header
        container = self.extract_chapter_container(soup)
        body_candidates: list[str] = []
        if container is not None:
            for child in list(container.children)[:5]:
                if isinstance(child, Tag) and child.name.lower() in ("h1", "h2", "h3", "h4", "p"):
                    txt = clean_whitespace(child.get_text(" "))
                    if txt and len(txt) <= 180:
                        body_candidates.append(txt)

        header_candidates: list[str] = []
        for sel in (".chapter-title", ".chr-title", "article h1", "article h2", "h1", "h2"):
            for node in soup.select(sel):
                txt = clean_whitespace(node.get_text(" "))
                if txt and len(txt) <= 180 and not SITE_SUFFIX_RE.search(txt):
                    header_candidates.append(txt)

        for candidate in [*body_candidates, *header_candidates]:
            if CHAPTER_HEADING_WITH_SUBTITLE_RE.match(candidate):
                return self._dedupe_chapter_prefix(candidate)

        # 2. Derive from <title> removing "- Novel Phoenix" and the novel name
        raw_page_title = clean_whitespace(soup.title.string if soup.title and soup.title.string else "")
        if raw_page_title:
            derived = SITE_SUFFIX_RE.sub("", raw_page_title).strip()
            novel_name = self._find_novel_name_on_chapter_page(soup)
            if novel_name:
                derived = re.sub(
                    rf"\s*[-|–—]\s*{re.escape(novel_name)}\s*$",
                    "",
                    derived,
                    flags=re.IGNORECASE,
                ).strip()

            # Standard Novel Phoenix <title> pattern: "Chapter N - Novel Name"
            pattern_match = re.match(
                r"^(Chapter\s+\d+(?:\s*:\s*[^\-–—|]+)?)\s*[-–—|]\s*.+$",
                derived,
                re.IGNORECASE,
            )
            if pattern_match:
                derived = pattern_match.group(1).strip()

            derived = self._dedupe_chapter_prefix(derived)
            if derived and CHAPTER_HEADING_BARE_RE.match(derived):
                return derived

        # 3. Bare "Chapter N" heading if present
        for candidate in [*body_candidates, *header_candidates]:
            if CHAPTER_HEADING_BARE_RE.match(candidate):
                return self._dedupe_chapter_prefix(candidate)

        return fallback
