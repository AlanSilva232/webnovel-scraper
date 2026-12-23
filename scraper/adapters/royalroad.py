from __future__ import annotations

import json
import re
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


class RoyalRoadAdapter(BaseAdapter):
    """Adapter for RoyalRoad (royalroad.com)."""

    name = "royalroad"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        return "royalroad.com" in urlparse(url).netloc.lower()

    def _extract_chapters_from_script(self, soup: BeautifulSoup) -> list[tuple[str, str]]:
        for script in soup.find_all("script"):
            text = script.string or ""
            match = re.search(r"window\.chapters\s*=\s*(\[.*?\]);", text, re.S)
            if not match:
                continue
            try:
                data = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            links: list[tuple[str, str]] = []
            for item in data:
                if isinstance(item, dict) and item.get("url"):
                    links.append((str(item.get("title") or ""), str(item["url"])))
            if links:
                return links
        return []

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        title = (
            first_text(soup, [".fic-title h1", "h1.font-white", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or "Novel"
        )
        author = (
            first_text(soup, [".fic-title h4 a", 'meta[property="books:author"]'])
            or first_attr(soup, ['meta[name="twitter:creator"]'], ("content",))
            or "Unknown"
        )
        description = first_text(soup, [".description .hidden-content", ".description"])
        cover_url = first_attr(
            soup,
            [".cover-art-container img", ".fic-header img.thumbnail", 'meta[property="og:image"]'],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        # RoyalRoad embeds full chapter list in window.chapters even when paginated in HTML
        raw_links = self._extract_chapters_from_script(soup)
        if not raw_links:
            for a in soup.select("table#chapters tbody tr td:first-child a"):
                href = a.get("href")
                if isinstance(href, str) and href.strip():
                    raw_links.append((clean_whitespace(a.get_text(" ")), href))

        chapters = normalize_chapters(raw_links, url, auto_reverse=False)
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

    def extract_chapter_title(self, soup: BeautifulSoup, fallback: str) -> str:
        return first_text(soup, [".fic-header h1", "h1.font-white", "h1"]) or fallback

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        return soup.select_one(".chapter-inner.chapter-content") or soup.select_one(".chapter-content")
