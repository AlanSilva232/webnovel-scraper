from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse

from scraper.adapters import detect_adapter
from scraper.adapters.base import clean_whitespace, make_soup
from scraper.http_client import BlockedError, FetchError, HttpClient
from scraper.models import NovelInfo, safe_filename, slugify


@dataclass
class TrackedNovel:
    title: str
    url: str = ""
    source: str = ""
    language: str = "en"
    local_chapters: int = 0
    last_local_index: int = 0
    cache_dir: Path | None = None
    has_translation: bool = False
    translator_engine: str | None = None


@dataclass
class SearchCandidate:
    site: str
    title: str
    url: str
    similarity: float
    total_chapters: int = 0


@dataclass
class UpdateCheckResult:
    novel: TrackedNovel
    status: str  # "has_updates", "up_to_date", "not_found", "error"
    remote_chapters: int = 0
    new_chapters: int = 0
    resolved_url: str = ""
    resolved_source: str = ""
    found_via_search: bool = False
    error: str = ""
    candidates: list[SearchCandidate] = field(default_factory=list)


def _normalize_title_for_match(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text or "")
    ascii_txt = norm.encode("ascii", "ignore").decode("ascii").lower()
    ascii_txt = re.sub(r"[^a-z0-9]+", " ", ascii_txt).strip()
    return ascii_txt


def title_similarity(query: str, candidate: str) -> float:
    a = _normalize_title_for_match(query)
    b = _normalize_title_for_match(candidate)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    # Boost when one fully contains the other (e.g. subtitle appended)
    if a in b or b in a:
        shorter = min(len(a), len(b))
        longer = max(len(a), len(b))
        ratio = max(ratio, 0.8 + 0.2 * (shorter / longer))
    return ratio


def _count_chapters_in_dir(chapter_dir: Path) -> tuple[int, int]:
    """Return (count, max_index) for cached chapter JSON files in a folder."""
    if not chapter_dir.exists() or not chapter_dir.is_dir():
        return 0, 0
    count = 0
    max_idx = 0
    for f in chapter_dir.glob("*.json"):
        count += 1
        m = re.match(r"^(\d+)$", f.stem)
        if m:
            idx = int(m.group(1))
            if idx > max_idx:
                max_idx = idx
    return count, max_idx


def _estimate_chapters_from_output_dir(novel_dir: Path) -> tuple[int, int]:
    """Infer chapter count/max index from filenames like 'Vol. 01 (Cap. 001-100).html/.epub'."""
    max_cap = 0
    found_any = False
    patterns = [
        *list(novel_dir.glob("*.epub")),
        *list((novel_dir / "Leitor").glob("*.html") if (novel_dir / "Leitor").is_dir() else []),
    ]
    for p in patterns:
        m = re.search(r"Cap\.\s*(\d+)\s*-\s*(\d+)", p.name, re.IGNORECASE)
        if m:
            found_any = True
            end_cap = int(m.group(2))
            if end_cap > max_cap:
                max_cap = end_cap
    return (max_cap if found_any else 0), max_cap


def discover_tracked_novels(
    cache_dir: Path | str = ".cache",
    output_dir: Path | str = "output",
    library_file: Path | str = "biblioteca.json",
) -> list[TrackedNovel]:
    """Discover tracked novels from .cache/, biblioteca.json, and output/ (including novels missing a URL)."""
    cache_base = Path(cache_dir)
    output_base = Path(output_dir)
    lib_path = Path(library_file)

    tracked: list[TrackedNovel] = []
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()

    # 1. Discover from .cache/*/novel.json
    if cache_base.exists():
        for folder in sorted(cache_base.iterdir()):
            if not folder.is_dir():
                continue
            novel_file = folder / "novel.json"
            if not novel_file.exists():
                continue
            try:
                data = json.loads(novel_file.read_text(encoding="utf-8"))
            except Exception:
                continue

            title = str(data.get("title") or folder.name).strip()
            url = str(data.get("url") or "").strip()
            source = str(data.get("source") or "").strip()
            language = str(data.get("language") or "en").strip()

            orig_count, orig_max = _count_chapters_in_dir(folder / "chapters")
            tr_dirs = sorted(
                [d for d in folder.iterdir() if d.is_dir() and d.name.startswith("chapters_pt")],
                key=lambda d: len(list(d.glob("*.json"))),
                reverse=True,
            )
            tr_count, tr_max = (0, 0)
            tr_engine: str | None = None
            if tr_dirs:
                tr_count, tr_max = _count_chapters_in_dir(tr_dirs[0])
                if tr_count > 0:
                    suffix = tr_dirs[0].name.replace("chapters_pt", "").lstrip("_-")
                    tr_engine = suffix or "google"

            local_count = max(orig_count, tr_count)
            last_idx = max(orig_max, tr_max)
            if local_count == 0 and not url:
                continue

            tracked.append(
                TrackedNovel(
                    title=title,
                    url=url,
                    source=source,
                    language=language,
                    local_chapters=local_count,
                    last_local_index=last_idx,
                    cache_dir=folder,
                    has_translation=tr_count > 0,
                    translator_engine=tr_engine,
                )
            )
            seen_titles.add(_normalize_title_for_match(title))
            if url:
                seen_urls.add(url.rstrip("/").lower())

    # 2. Discover extra entries from biblioteca.json (user-managed list)
    if lib_path.exists():
        try:
            raw_lib = json.loads(lib_path.read_text(encoding="utf-8"))
            entries = raw_lib if isinstance(raw_lib, list) else raw_lib.get("novels", [])
            for item in entries:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                url = str(item.get("url") or "").strip()
                if not title and not url:
                    continue
                norm_title = _normalize_title_for_match(title)
                norm_url = url.rstrip("/").lower()
                if (norm_url and norm_url in seen_urls) or (norm_title and norm_title in seen_titles):
                    continue
                tracked.append(
                    TrackedNovel(
                        title=title or url,
                        url=url,
                        source=str(item.get("source") or ""),
                        local_chapters=int(item.get("local_chapters") or 0),
                        last_local_index=int(item.get("last_local_index") or 0),
                    )
                )
                if norm_title:
                    seen_titles.add(norm_title)
                if norm_url:
                    seen_urls.add(norm_url)
        except Exception:
            pass

    # 3. Discover novels in output/ that have no cache entry (so they have no URL -> trigger fallback search)
    if output_base.exists():
        for novel_dir in sorted(output_base.iterdir()):
            if not novel_dir.is_dir():
                continue
            title = novel_dir.name
            norm_title = _normalize_title_for_match(title)
            if not norm_title or norm_title in seen_titles:
                continue
            est_count, est_max = _estimate_chapters_from_output_dir(novel_dir)
            if est_count == 0:
                continue
            tracked.append(
                TrackedNovel(
                    title=title,
                    url="",
                    source="",
                    local_chapters=est_count,
                    last_local_index=est_max,
                )
            )
            seen_titles.add(norm_title)

    return tracked


def _search_royalroad(query: str, http: HttpClient) -> list[tuple[str, str]]:
    url = f"https://www.royalroad.com/fictions/search?title={quote_plus(query)}"
    html = http.get(url)
    soup = make_soup(html)
    results: list[tuple[str, str]] = []
    for a in soup.select(".fiction-list-item .fiction-title a, h2.fiction-title a"):
        href = a.get("href")
        if isinstance(href, str) and "/fiction/" in href:
            results.append((clean_whitespace(a.get_text(" ")), urljoin(url, href)))
    return results


def _search_novelfull(query: str, http: HttpClient) -> list[tuple[str, str]]:
    url = f"https://novelfull.net/search?keyword={quote_plus(query)}"
    html = http.get(url)
    soup = make_soup(html)
    results: list[tuple[str, str]] = []
    for a in soup.select(".list-novel h3.novel-title a, h3.novel-title a"):
        href = a.get("href")
        if isinstance(href, str) and href.strip():
            title = str(a.get("title") or a.get_text(" "))
            results.append((clean_whitespace(title), urljoin(url, href)))
    return results


def _search_novelbin(query: str, http: HttpClient) -> list[tuple[str, str]]:
    url = f"https://novelbin.me/search?keyword={quote_plus(query)}"
    html = http.get(url)
    soup = make_soup(html)
    results: list[tuple[str, str]] = []
    for a in soup.select(".list-novel h3.novel-title a, h3.novel-title a"):
        href = a.get("href")
        if isinstance(href, str) and href.strip():
            title = str(a.get("title") or a.get_text(" "))
            results.append((clean_whitespace(title), urljoin(url, href)))
    return results


def _search_novelphoenix(query: str, http: HttpClient) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    # 1. Try direct slug probe (very reliable for Novel Phoenix's /novel/<slug> URLs)
    direct_slug = slugify(query, max_len=100)
    if direct_slug:
        direct_url = f"https://novelphoenix.com/novel/{direct_slug}"
        try:
            html = http.get(direct_url)
            soup = make_soup(html)
            h1 = soup.select_one("h1")
            if h1 and clean_whitespace(h1.get_text(" ")):
                results.append((clean_whitespace(h1.get_text(" ")), direct_url))
        except FetchError:
            pass

    # 2. Also try search page if direct probe didn't find it
    if not results:
        search_url = f"https://novelphoenix.com/search?keyword={quote_plus(query)}"
        html = http.get(search_url)
        soup = make_soup(html)
        for a in soup.select('a[href*="/novel/"]'):
            href = a.get("href")
            if not isinstance(href, str) or "/chapter-" in href.lower():
                continue
            title = clean_whitespace(a.get_text(" ") or str(a.get("title") or ""))
            if title:
                results.append((title, urljoin(search_url, href)))
    return results


def _search_scribblehub(query: str, http: HttpClient) -> list[tuple[str, str]]:
    url = f"https://www.scribblehub.com/?s={quote_plus(query)}&post_type=seriesplans"
    html = http.get(url)
    soup = make_soup(html)
    results: list[tuple[str, str]] = []
    for a in soup.select(".search_title a"):
        href = a.get("href")
        if isinstance(href, str) and "/series/" in href:
            results.append((clean_whitespace(a.get_text(" ")), urljoin(url, href)))
    return results


def _search_novelmania(query: str, http: HttpClient) -> list[tuple[str, str]]:
    url = f"https://novelmania.com.br/novels?titulo={quote_plus(query)}"
    html = http.get(url)
    soup = make_soup(html)
    results: list[tuple[str, str]] = []
    for a in soup.select('a[href*="/novels/"]'):
        href = a.get("href")
        if not isinstance(href, str) or "/capitulos/" in href.lower():
            continue
        heading = a.select_one("h2, h3, h5, strong")
        title = clean_whitespace(heading.get_text(" ") if heading else a.get_text(" "))
        if title:
            results.append((title, urljoin(url, href)))
    return results


SEARCH_PROVIDERS = (
    ("novelphoenix", _search_novelphoenix),
    ("royalroad", _search_royalroad),
    ("novelfull", _search_novelfull),
    ("novelbin", _search_novelbin),
    ("scribblehub", _search_scribblehub),
    ("novelmania", _search_novelmania),
)


def _fetch_remote_info(url: str, http: HttpClient) -> NovelInfo:
    raw_html = http.get(url)
    soup = make_soup(raw_html)
    adapter = detect_adapter(url, soup)
    return adapter.get_novel_info(url, soup, http)


def search_supported_sites(
    title: str,
    http: HttpClient,
    min_similarity: float = 0.72,
    exclude_url: str | None = None,
    max_inspect: int = 3,
    providers=None,
) -> list[SearchCandidate]:
    """Search known supported sites by novel title and inspect the best matches for chapter counts."""
    active_providers = providers if providers is not None else SEARCH_PROVIDERS
    excluded_norm = (exclude_url or "").rstrip("/").lower()

    raw_candidates: list[SearchCandidate] = []
    seen_urls: set[str] = set()

    for site_name, fn in active_providers:
        try:
            hits = fn(title, http)
        except (FetchError, BlockedError, Exception):
            continue

        for cand_title, cand_url in hits:
            norm_url = cand_url.rstrip("/").lower()
            if norm_url == excluded_norm or norm_url in seen_urls:
                continue
            sim = title_similarity(title, cand_title)
            if sim < min_similarity:
                continue
            seen_urls.add(norm_url)
            raw_candidates.append(
                SearchCandidate(
                    site=site_name,
                    title=cand_title,
                    url=cand_url,
                    similarity=sim,
                )
            )

    raw_candidates.sort(key=lambda c: c.similarity, reverse=True)
    top = raw_candidates[:max_inspect]

    inspected: list[SearchCandidate] = []
    for cand in top:
        try:
            info = _fetch_remote_info(cand.url, http)
            cand.total_chapters = len(info.chapters)
            if info.title:
                cand.title = info.title
            if cand.total_chapters > 0:
                inspected.append(cand)
        except (FetchError, BlockedError, Exception):
            continue

    # Prefer strong title match, breaking ties by highest chapter count
    inspected.sort(key=lambda c: (round(c.similarity, 2), c.total_chapters), reverse=True)
    return inspected


def check_novel_update(
    novel: TrackedNovel,
    http: HttpClient,
    allow_search_fallback: bool = True,
    providers=None,
) -> UpdateCheckResult:
    """Check a tracked novel via saved URL; if missing or unavailable, search supported sites."""
    saved_error = ""

    if novel.url and urlparse(novel.url).scheme.startswith("http"):
        try:
            info = _fetch_remote_info(novel.url, http)
            remote_count = len(info.chapters)
            if remote_count > 0:
                new_count = max(0, remote_count - novel.last_local_index)
                if novel.local_chapters < novel.last_local_index:
                    new_count = max(new_count, remote_count - novel.local_chapters)
                status = "has_updates" if new_count > 0 else "up_to_date"
                return UpdateCheckResult(
                    novel=novel,
                    status=status,
                    remote_chapters=remote_count,
                    new_chapters=new_count,
                    resolved_url=novel.url,
                    resolved_source=info.source or novel.source,
                    found_via_search=False,
                )
            saved_error = "Nenhum capítulo listado no link salvo"
        except (BlockedError, FetchError, Exception) as exc:
            saved_error = str(exc)
    else:
        saved_error = "Sem link salvo"

    if not allow_search_fallback:
        return UpdateCheckResult(
            novel=novel,
            status="error",
            error=saved_error,
        )

    candidates = search_supported_sites(
        novel.title,
        http,
        exclude_url=novel.url or None,
        providers=providers,
    )
    if not candidates:
        return UpdateCheckResult(
            novel=novel,
            status="not_found",
            error=saved_error,
        )

    best = candidates[0]
    new_count = max(0, best.total_chapters - novel.last_local_index)
    status = "has_updates" if new_count > 0 else "up_to_date"
    return UpdateCheckResult(
        novel=novel,
        status=status,
        remote_chapters=best.total_chapters,
        new_chapters=new_count,
        resolved_url=best.url,
        resolved_source=best.site,
        found_via_search=True,
        error=saved_error,
        candidates=candidates,
    )


def volume_start_for_update(last_local_index: int, chapters_per_volume: int = 100) -> int:
    """Return the first chapter of the volume to regenerate so partial volumes stay complete using cache."""
    if last_local_index <= 0:
        return 1
    next_cap = last_local_index + 1
    return ((next_cap - 1) // chapters_per_volume) * chapters_per_volume + 1
