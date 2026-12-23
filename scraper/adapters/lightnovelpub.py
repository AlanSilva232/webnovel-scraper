from __future__ import annotations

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
    "lightnovelworld",
    "lightnovelpub",
    "lightnovelcave",
    "webnovelpub",
    "novelpub",
    "lightnovelbox",
)


class LightNovelPubAdapter(BaseAdapter):
    """Adapter for LightNovelWorld / LightNovelPub / LightNovelCave family."""

    name = "lightnovelpub"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        host = urlparse(url).netloc.lower()
        if any(h in host for h in KNOWN_HOSTS):
            return True
        if soup.select_one("#chapter-container") and soup.select_one(".novel-title"):
            return True
        return False

    @staticmethod
    def _parse_chapters(soup: BeautifulSoup) -> list[tuple[str, str]]:
        links: list[tuple[str, str]] = []
        for a in soup.select("ul.chapter-list li a"):
            href = a.get("href")
            if not isinstance(href, str) or not href.strip():
                continue
            title_el = a.select_one(".chapter-title")
            title = clean_whitespace(title_el.get_text(" ")) if title_el else (a.get("title") or a.get_text(" "))
            links.append((clean_whitespace(str(title)), href))
        return links

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        title = (
            first_text(soup, ["h1.novel-title", ".main-head h1", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or "Novel"
        )
        author = first_text(soup, [".author a span", ".author a", '[itemprop="author"]']) or "Unknown"
        description = first_text(soup, [".summary .content", ".description"])
        cover_url = first_attr(
            soup,
            [".cover img", ".fixed-img img", 'meta[property="og:image"]'],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        chapters_url = url.rstrip("/")
        if not chapters_url.endswith("/chapters"):
            chapters_url += "/chapters"

        all_links: list[tuple[str, str]] = []
        seen_pages: set[str] = set()
        next_url: str | None = chapters_url

        for _ in range(120):
            if not next_url or next_url in seen_pages:
                break
            seen_pages.add(next_url)
            try:
                page_html = http.get(next_url)
            except FetchError:
                break
            page_soup = make_soup(page_html)
            page_links = self._parse_chapters(page_soup)
            if not page_links:
                break
            all_links.extend(page_links)

            next_a = page_soup.select_one(
                "li.PagedList-skipToNext a, a[rel='next'], .pagination li.next a"
            )
            if next_a and next_a.get("href"):
                next_url = urljoin(next_url, str(next_a["href"]))
            else:
                next_url = None

        if not all_links:
            all_links = self._parse_chapters(soup)

        chapters = normalize_chapters(all_links, url, auto_reverse=True)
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
        return first_text(soup, [".chapter-title", "h1 .chapter-title", "h2", "h1"]) or fallback

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        return soup.select_one("#chapter-container") or soup.select_one(".chapter-content")
