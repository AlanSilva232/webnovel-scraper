from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from scraper.adapters.base import (
    BaseAdapter,
    clean_whitespace,
    detect_language,
    first_attr,
    first_text,
    make_soup,
    normalize_chapters,
)
from scraper.http_client import FetchError, HttpClient
from scraper.models import NovelInfo

KNOWN_HOSTS = (
    "novelbin",
    "novelfull",
    "readnovelfull",
    "allnovelfull",
    "freewebnovel",
    "novelnext",
    "novelfire",
    "boxnovel",
)


class NovelFullAdapter(BaseAdapter):
    """Adapter for NovelBin, NovelFull, ReadNovelFull, FreeWebNovel and clones."""

    name = "novelfull"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        host = urlparse(url).netloc.lower()
        if any(h in host for h in KNOWN_HOSTS):
            return True
        if soup.select_one("#rating[data-novel-id]") and soup.select_one(".books .book, .info-meta, .info"):
            return True
        if soup.select_one("ul.list-chapter") and soup.select_one(".books .book"):
            return True
        return False

    def _find_novel_id(self, soup: BeautifulSoup) -> str | None:
        for sel, attr in (
            ("#rating[data-novel-id]", "data-novel-id"),
            ("div[data-novel-id]", "data-novel-id"),
            ("input#novel-id", "value"),
            ("input[name='novel_id']", "value"),
        ):
            el = soup.select_one(sel)
            if el and el.get(attr):
                return str(el[attr]).strip()
        return None

    def _fetch_ajax_chapters(self, url: str, novel_id: str, http: HttpClient) -> list[tuple[str, str]]:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        endpoints = (
            f"{origin}/ajax/chapter-archive?novelId={novel_id}",
            f"{origin}/ajax/chapter-option?novelId={novel_id}",
            f"{origin}/ajax-chapter-option?novelId={novel_id}",
        )
        for ep in endpoints:
            try:
                html = http.get(ep, headers={"X-Requested-With": "XMLHttpRequest"})
            except FetchError:
                continue
            sub_soup = make_soup(html)
            links: list[tuple[str, str]] = []
            for a in sub_soup.select("ul.list-chapter li a, .list-chapter a, a[href]"):
                href = a.get("href")
                if isinstance(href, str) and href.strip():
                    title = a.get("title") or a.get_text(" ")
                    links.append((clean_whitespace(str(title)), href))
            if not links:
                for opt in sub_soup.select("option[value]"):
                    href = opt.get("value")
                    if isinstance(href, str) and href.strip():
                        links.append((clean_whitespace(opt.get_text(" ")), href))
            if links:
                return links
        return []

    @staticmethod
    def _parse_page_chapters(soup: BeautifulSoup) -> list[tuple[str, str]]:
        links: list[tuple[str, str]] = []
        for a in soup.select("ul.list-chapter li a, #list-chapter ul li a, #idData li a"):
            href = a.get("href")
            if isinstance(href, str) and href.strip():
                title = a.get("title") or a.get_text(" ")
                links.append((clean_whitespace(str(title)), href))
        return links

    def _fetch_paginated_chapters(
        self, url: str, first_soup: BeautifulSoup, http: HttpClient, max_pages: int = 120
    ) -> list[tuple[str, str]]:
        all_links = self._parse_page_chapters(first_soup)
        seen_pages = {url}
        current_soup = first_soup

        for _ in range(max_pages - 1):
            next_a = current_soup.select_one(
                "ul.pagination li.next:not(.disabled) a, "
                "a[rel='next'], "
                ".pagination a.next"
            )
            if not next_a or not next_a.get("href"):
                break
            next_url = urljoin(url, str(next_a["href"]))
            if next_url in seen_pages:
                break
            seen_pages.add(next_url)
            try:
                html = http.get(next_url)
            except FetchError:
                break
            current_soup = make_soup(html)
            page_links = self._parse_page_chapters(current_soup)
            if not page_links:
                break
            all_links.extend(page_links)
        return all_links

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        title = (
            first_text(soup, ["h3.title", "h1.tit", "h1.title", ".books h3", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or "Novel"
        )
        author = first_text(
            soup,
            [
                ".info a[href*='author']",
                ".info-meta a[href*='author']",
                ".meta a[href*='author']",
            ],
        ) or "Desconhecido"

        description = first_text(soup, [".desc-text", ".inner", "#tab-description"])
        cover_url = first_attr(
            soup,
            [".book img", ".books img", ".pic img", 'meta[property="og:image"]'],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        raw_links: list[tuple[str, str]] = []
        novel_id = self._find_novel_id(soup)
        if novel_id:
            raw_links = self._fetch_ajax_chapters(url, novel_id, http)
        if not raw_links:
            raw_links = self._fetch_paginated_chapters(url, soup, http)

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

    def extract_chapter_title(self, soup: BeautifulSoup, fallback: str) -> str:
        title = first_text(
            soup,
            [
                ".chr-title .chr-text",
                "a.chr-title",
                "h2 .chapter-text",
                ".chapter-title",
                "span.chapter-text",
                "h1",
            ],
        )
        # Strip trailing site name like " - NovelBin"
        if title:
            title = re.sub(r"\s*[-|]\s*(NovelBin|NovelFull|FreeWebNovel).*$", "", title, flags=re.I)
        return title or fallback

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        for sel in (
            "#chr-content",
            "#chapter-content",
            ".chr-c",
            "#article",
            ".txt",
            ".chapter-c",
        ):
            node = soup.select_one(sel)
            if node and len(clean_whitespace(node.get_text(" "))) > 80:
                return node
        return None
