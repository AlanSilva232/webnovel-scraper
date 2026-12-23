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


class MadaraAdapter(BaseAdapter):
    """WordPress Madara theme adapter (Central Novel, Vulcan, Kiniga, BoxNovel, etc.)."""

    name = "madara"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        if soup.select_one("li.wp-manga-chapter"):
            return True
        if soup.select_one("#manga-chapters-holder, .manga-chapters-holder"):
            return True
        if soup.select_one(".post-title") and soup.select_one(".summary_image"):
            return True
        if soup.select_one("div.reading-content .text-left"):
            return True
        return False

    def _fetch_chapters_ajax(self, url: str, soup: BeautifulSoup, http: HttpClient) -> list[tuple[str, str]]:
        # Modern Madara endpoint: POST <novel_url>/ajax/chapters/
        ajax_url = url.rstrip("/") + "/ajax/chapters/"
        try:
            html = http.post(ajax_url, headers={"X-Requested-With": "XMLHttpRequest"})
            ajax_soup = make_soup(html)
            links = self._parse_chapter_links(ajax_soup)
            if links:
                return links
        except FetchError:
            pass

        # Legacy Madara endpoint: POST /wp-admin/admin-ajax.php
        holder = soup.select_one("#manga-chapters-holder[data-id]")
        if holder and holder.get("data-id"):
            parsed = urlparse(url)
            wp_ajax = f"{parsed.scheme}://{parsed.netloc}/wp-admin/admin-ajax.php"
            try:
                html = http.post(
                    wp_ajax,
                    data={"action": "manga_get_chapters", "manga": holder["data-id"]},
                    headers={"X-Requested-With": "XMLHttpRequest"},
                )
                ajax_soup = make_soup(html)
                links = self._parse_chapter_links(ajax_soup)
                if links:
                    return links
            except FetchError:
                pass

        return []

    @staticmethod
    def _parse_chapter_links(soup: BeautifulSoup) -> list[tuple[str, str]]:
        links: list[tuple[str, str]] = []
        for a in soup.select("li.wp-manga-chapter > a, li.wp-manga-chapter a"):
            href = a.get("href")
            if isinstance(href, str) and href.strip():
                links.append((clean_whitespace(a.get_text(" ")), href))
        return links

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        # Remove badge spans inside title (e.g., "HOT", "NEW")
        title_node = soup.select_one(".post-title h1") or soup.select_one("h1")
        if title_node:
            for badge in title_node.select("span.manga-title-badges"):
                badge.decompose()
            title = clean_whitespace(title_node.get_text(" "))
        else:
            title = first_attr(soup, ['meta[property="og:title"]'], ("content",)) or "Novel"

        author = first_text(soup, [".author-content a", ".author-content"]) or "Desconhecido"
        description = first_text(
            soup,
            [
                ".description-summary .summary__content",
                ".summary__content",
                ".manga-excerpt",
            ],
        )
        cover_url = first_attr(
            soup,
            [".summary_image img", 'meta[property="og:image"]'],
        )
        if cover_url:
            cover_url = urljoin(url, cover_url)

        raw_links = self._parse_chapter_links(soup)
        if not raw_links:
            raw_links = self._fetch_chapters_ajax(url, soup, http)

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

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        for sel in (
            ".reading-content .text-left",
            ".reading-content",
            ".entry-content",
            ".chapter-content",
        ):
            node = soup.select_one(sel)
            if node and len(clean_whitespace(node.get_text(" "))) > 80:
                return node
        return None
