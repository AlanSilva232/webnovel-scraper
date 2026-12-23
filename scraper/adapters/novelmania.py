from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from scraper.adapters.base import (
    BaseAdapter,
    clean_whitespace,
    first_attr,
    first_text,
    normalize_chapters,
)
from scraper.http_client import HttpClient
from scraper.models import NovelInfo


class NovelManiaAdapter(BaseAdapter):
    """Adapter for NovelMania (novelmania.com.br)."""

    name = "novelmania"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        return "novelmania.com.br" in urlparse(url).netloc.lower()

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        title = (
            first_text(soup, [".novel-info h1", "h1.font-slab", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or "Novel"
        )
        author = first_text(
            soup,
            [
                ".novel-info .authors a",
                ".novel-info span.authors",
                'meta[name="author"]',
            ],
        ) or "Desconhecido"

        description = first_text(soup, ["#sinopse .text", "#sinopse", ".text"])
        cover_url = first_attr(
            soup,
            [".novel-img img", ".thumb img", 'meta[property="og:image"]'],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        novel_path = urlparse(url).path.rstrip("/")
        raw_links: list[tuple[str, str]] = []
        selectors = [
            "#capitulos a[href*='/capitulos/']",
            ".accordion a[href*='/capitulos/']",
            "a[href*='/capitulos/']",
        ]
        for sel in selectors:
            found = soup.select(sel)
            for a in found:
                href = a.get("href")
                if not isinstance(href, str) or not href.strip():
                    continue
                full = urljoin(url, href)
                if novel_path and novel_path not in urlparse(full).path:
                    continue
                # Extract clean chapter label (avoid date/badge clutter)
                strong = a.select_one("strong")
                label = clean_whitespace(strong.get_text(" ")) if strong else clean_whitespace(a.get_text(" "))
                raw_links.append((label, full))
            if raw_links:
                break

        chapters = normalize_chapters(raw_links, url, auto_reverse=True)
        return NovelInfo(
            url=url,
            title=title,
            author=author,
            description=description,
            cover_url=cover_url,
            language="pt",
            source=self.name,
            chapters=chapters,
        )

    def extract_chapter_title(self, soup: BeautifulSoup, fallback: str) -> str:
        return first_text(soup, [".chap-title h2", ".chap-title", "h2", "h1"]) or fallback

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        for sel in ("#chapter-content", ".chapter-content", "#chapter-body", "article"):
            node = soup.select_one(sel)
            if node and len(clean_whitespace(node.get_text(" "))) > 80:
                return node
        return None
