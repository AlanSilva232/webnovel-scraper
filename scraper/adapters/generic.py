from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from scraper.adapters.base import (
    BaseAdapter,
    clean_whitespace,
    detect_language,
    first_attr,
    first_text,
    normalize_chapters,
)
from scraper.http_client import HttpClient
from scraper.models import NovelInfo

CHAPTER_CONTAINER_SELECTORS = [
    ".eplister ul li a",
    ".chapter-list a",
    "#chapter-list a",
    ".chapters-list a",
    "#chapters a",
    ".list-chapter a",
    ".wp-manga-chapter a",
    ".toc a",
    "ul.chapters li a",
    "ol.chapters li a",
]

CHAPTER_HINT_RE = re.compile(
    r"(?:cap[íi]tulo|cap[-_\s.]?\d|chapter|ch[-_\s.]?\d|c[-_]?\d+|ep[-_\s.]?\d|vol[-_\s.]?\d|pr[óo]logo|prologue)",
    re.IGNORECASE,
)

CONTENT_SELECTORS = [
    "#chapter-content",
    ".chapter-content",
    "#chr-content",
    ".chr-c",
    "#chapter-container",
    ".reading-content",
    "#chp_raw",
    ".chp_raw",
    ".epcontent",
    ".entry-content",
    ".post-content",
    ".novel-content",
    ".story-content",
    "article .content",
    "article",
    "main",
]

IGNORE_LINK_TEXT_RE = re.compile(
    r"^(home|in[íi]cio|login|entrar|registrar|contato|contact|sobre|about|privacidade|privacy|dmca|discord|patreon)$",
    re.IGNORECASE,
)


class GenericAdapter(BaseAdapter):
    """Heuristic fallback adapter that works on generic WordPress/HTML novel sites."""

    name = "generic"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        return True

    def _find_chapters_in_containers(self, soup: BeautifulSoup) -> list[tuple[str, str]]:
        best: list[tuple[str, str]] = []
        for sel in CHAPTER_CONTAINER_SELECTORS:
            nodes = soup.select(sel)
            if len(nodes) > len(best):
                parsed = []
                for a in nodes:
                    href = a.get("href")
                    if isinstance(href, str) and href.strip():
                        text = clean_whitespace(a.get_text(" ")) or str(a.get("title") or "")
                        if text and not IGNORE_LINK_TEXT_RE.match(text):
                            parsed.append((text, href))
                if len(parsed) > len(best):
                    best = parsed
        return best

    def _find_chapters_by_cluster(self, url: str, soup: BeautifulSoup) -> list[tuple[str, str]]:
        """Group same-domain links sharing a URL prefix that look like chapters."""
        base_host = urlparse(url).netloc.lower()
        groups: dict[str, list[tuple[str, str]]] = defaultdict(list)

        # Exclude header/footer/nav links when scanning whole page
        for a in soup.find_all("a", href=True):
            if a.find_parent(["header", "footer", "nav"]):
                continue
            href = str(a["href"]).strip()
            if not href or href.startswith(("#", "javascript:", "mailto:")):
                continue
            full_url, _ = urldefrag(urljoin(url, href))
            parsed = urlparse(full_url)
            if parsed.netloc.lower() != base_host:
                continue
            if full_url.rstrip("/") == url.rstrip("/"):
                continue

            text = clean_whitespace(a.get_text(" "))
            if not text or len(text) > 160 or IGNORE_LINK_TEXT_RE.match(text):
                continue

            if not (CHAPTER_HINT_RE.search(text) or CHAPTER_HINT_RE.search(parsed.path)):
                continue

            parts = [p for p in parsed.path.split("/") if p]
            prefix = "/" + "/".join(parts[:-1]) if len(parts) > 1 else "/"
            groups[prefix].append((text, full_url))

        if not groups:
            return []
        best_group = max(groups.values(), key=len)
        return best_group if len(best_group) >= 2 else []

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        title = (
            first_text(soup, ["h1.entry-title", "h1.novel-title", "h1.title", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or clean_whitespace(soup.title.string if soup.title and soup.title.string else "")
            or "Novel"
        )
        # Trim common site suffix after " - " or " | "
        if " | " in title:
            title = title.split(" | ")[0].strip()

        author = (
            first_text(soup, ['[itemprop="author"]', ".author a", ".author", ".byline a"])
            or first_attr(soup, ['meta[name="author"]'], ("content",))
            or "Desconhecido"
        )
        description = (
            first_text(soup, [".summary", ".synopsis", ".description", ".sinopse", ".entry-summary"])
            or first_attr(soup, ['meta[property="og:description"]', 'meta[name="description"]'], ("content",))
            or ""
        )
        cover_url = first_attr(
            soup,
            [
                ".thumb img",
                ".cover img",
                ".novel-cover img",
                ".book-cover img",
                'meta[property="og:image"]',
            ],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        raw_links = self._find_chapters_in_containers(soup)
        if len(raw_links) < 2:
            clustered = self._find_chapters_by_cluster(url, soup)
            if len(clustered) > len(raw_links):
                raw_links = clustered

        chapters = normalize_chapters(raw_links, url, auto_reverse=True)
        lang = detect_language(soup, f"{title} {description}")

        return NovelInfo(
            url=url,
            title=title,
            author=author,
            description=description,
            cover_url=cover_url,
            language=lang,
            source=self.name,
            chapters=chapters,
        )

    @staticmethod
    def score_content_container(soup: BeautifulSoup) -> Tag | None:
        """Heuristic DOM scoring: pick container with richest paragraph text & low link density."""
        best_node: Tag | None = None
        best_score = 0.0

        for candidate in soup.find_all(["div", "article", "section", "main"]):
            if candidate.find_parent(["header", "footer", "nav"]):
                continue
            paragraphs = candidate.find_all("p", recursive=False)
            if len(paragraphs) < 2:
                paragraphs = candidate.find_all("p")
            if not paragraphs:
                continue

            p_text_len = sum(len(clean_whitespace(p.get_text(" "))) for p in paragraphs)
            if p_text_len < 150:
                continue

            link_text_len = sum(len(clean_whitespace(a.get_text(" "))) for a in candidate.find_all("a"))
            total_text_len = max(len(clean_whitespace(candidate.get_text(" "))), 1)
            link_density = link_text_len / total_text_len
            if link_density > 0.35:
                continue

            # Prefer the tightest wrapper around the paragraphs
            depth = len(list(candidate.parents))
            score = p_text_len * (1.0 - link_density) + depth * 15
            if score > best_score:
                best_score = score
                best_node = candidate

        return best_node

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        # 1. Try known content selectors first
        for sel in CONTENT_SELECTORS:
            node = soup.select_one(sel)
            if node:
                text_len = len(clean_whitespace(node.get_text(" ")))
                if text_len >= 200:
                    return node

        # 2. Fall back to DOM scoring heuristic
        return self.score_content_container(soup)
