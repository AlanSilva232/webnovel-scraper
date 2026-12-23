from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from scraper.adapters.base import (
    BaseAdapter,
    clean_whitespace,
    first_attr,
    first_text,
    make_soup,
    normalize_chapters,
)
from scraper.http_client import FetchError, HttpClient
from scraper.models import NovelInfo


class ScribbleHubAdapter(BaseAdapter):
    """Adapter for ScribbleHub (scribblehub.com)."""

    name = "scribblehub"

    def can_handle(self, url: str, soup: BeautifulSoup) -> bool:
        return "scribblehub.com" in urlparse(url).netloc.lower()

    def _fetch_all_chapters(self, url: str, post_id: str, http: HttpClient) -> list[tuple[str, str]]:
        ajax_url = "https://www.scribblehub.com/wp-admin/admin-ajax.php"
        try:
            html = http.post(
                ajax_url,
                data={
                    "action": "wi_getreleases_pagination",
                    "pagenum": "-1",
                    "mypostid": post_id,
                },
                headers={"X-Requested-With": "XMLHttpRequest", "Referer": url},
            )
            sub_soup = make_soup(html)
            links = self._parse_toc(sub_soup)
            if links:
                return links
        except FetchError:
            pass
        return []

    @staticmethod
    def _parse_toc(soup: BeautifulSoup) -> list[tuple[str, str]]:
        links: list[tuple[str, str]] = []
        for a in soup.select("ol.toc_ol li.toc_w a.toc_a, a.toc_a"):
            href = a.get("href")
            if isinstance(href, str) and href.strip():
                links.append((clean_whitespace(a.get_text(" ")), href))
        return links

    def get_novel_info(self, url: str, soup: BeautifulSoup, http: HttpClient) -> NovelInfo:
        title = (
            first_text(soup, [".fic_title", "h1"])
            or first_attr(soup, ['meta[property="og:title"]'], ("content",))
            or "Novel"
        )
        author = first_text(soup, [".auth_name_fic", ".author a"]) or "Unknown"
        description = first_text(soup, [".wi_fic_desc"])
        cover_url = first_attr(soup, [".fic_image img", 'meta[property="og:image"]'])
        if cover_url:
            cover_url = urljoin(url, cover_url)

        raw_links: list[tuple[str, str]] = []
        post_input = soup.select_one("input#mypostid")
        if post_input and post_input.get("value"):
            raw_links = self._fetch_all_chapters(url, str(post_input["value"]), http)
        if not raw_links:
            raw_links = self._parse_toc(soup)

        # ScribbleHub lists chapters newest first
        chapters = normalize_chapters(raw_links, url, auto_reverse=True)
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
        return first_text(soup, [".chapter-title", "h1"]) or fallback

    def extract_chapter_container(self, soup: BeautifulSoup) -> Tag | None:
        return soup.select_one("#chp_raw") or soup.select_one(".chp_raw")
