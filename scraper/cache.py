from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from scraper.models import ChapterContent, ChapterRef, NovelInfo, slugify


def normalize_novel_url(url: str) -> str:
    """Normalize a novel URL to lowercase host (without www/port) + path (no query/fragment)."""
    parsed = urlparse((url or "").strip())
    host = parsed.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    return f"{host}{path}" if path else host


def cache_key_from_url(url: str) -> str:
    """Create a stable, readable cache folder key derived from normalized novel URL."""
    normalized = normalize_novel_url(url)
    base_slug = slugify(normalized, max_len=100)
    if len(normalized) > 85:
        digest = hashlib.sha1(normalized.lower().encode("utf-8")).hexdigest()[:8]
        return f"{slugify(normalized, max_len=80)}-{digest}"
    return base_slug


class NovelCache:
    """Local JSON cache so interrupted downloads can resume immediately."""

    def __init__(
        self,
        novel_key: str,
        base_dir: Path | str = ".cache",
        novel_url: str | None = None,
    ) -> None:
        base = Path(base_dir)
        new_root = base / slugify(novel_key, max_len=100)
        chosen_root = new_root

        # Preserve compatibility with legacy caches (e.g. host-title) without moving/deleting files.
        # Only reuse an existing folder if its stored novel.json points to the exact same normalized URL.
        if novel_url and not self._has_cached_data(new_root) and base.exists():
            legacy_root = self._find_existing_by_url(base, novel_url, exclude=new_root)
            if legacy_root is not None:
                chosen_root = legacy_root

        self.root = chosen_root
        self.chapters_dir = self.root / "chapters"
        self.chapters_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _has_cached_data(folder: Path) -> bool:
        if not folder.exists() or not folder.is_dir():
            return False
        if (folder / "novel.json").exists():
            return True
        chapters_dir = folder / "chapters"
        return chapters_dir.exists() and any(chapters_dir.glob("*.json"))

    @staticmethod
    def _find_existing_by_url(base: Path, novel_url: str, exclude: Path) -> Path | None:
        target_norm = normalize_novel_url(novel_url)
        if not target_norm:
            return None
        for candidate in sorted(base.iterdir()):
            if not candidate.is_dir() or candidate == exclude:
                continue
            novel_file = candidate / "novel.json"
            if not novel_file.exists():
                continue
            try:
                data = json.loads(novel_file.read_text(encoding="utf-8"))
                stored_url = data.get("url")
                if isinstance(stored_url, str) and normalize_novel_url(stored_url) == target_norm:
                    return candidate
            except Exception:
                continue
        return None

    @property
    def _novel_file(self) -> Path:
        return self.root / "novel.json"

    def _chapter_file(self, index: int, variant: str | None = None) -> Path:
        if variant:
            folder = self.root / f"chapters_{slugify(variant)}"
            folder.mkdir(parents=True, exist_ok=True)
            return folder / f"{index:05d}.json"
        return self.chapters_dir / f"{index:05d}.json"

    def save_novel(self, novel: NovelInfo) -> None:
        payload = asdict(novel)
        tmp = self._novel_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._novel_file)

    def load_novel(self) -> NovelInfo | None:
        if not self._novel_file.exists():
            return None
        data = json.loads(self._novel_file.read_text(encoding="utf-8"))
        chapters = [ChapterRef(**ch) for ch in data.get("chapters", [])]
        return NovelInfo(
            url=data["url"],
            title=data["title"],
            author=data.get("author", "Desconhecido"),
            description=data.get("description", ""),
            cover_url=data.get("cover_url"),
            language=data.get("language", "pt"),
            source=data.get("source", "generic"),
            chapters=chapters,
        )

    def save_chapter(self, chapter: ChapterContent, variant: str | None = None) -> None:
        target = self._chapter_file(chapter.index, variant=variant)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(asdict(chapter), ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(target)

    def load_chapter(
        self,
        index: int,
        expected_url: str | None = None,
        variant: str | None = None,
    ) -> ChapterContent | None:
        target = self._chapter_file(index, variant=variant)
        if not target.exists():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if expected_url and data.get("url") != expected_url:
                return None
            if not data.get("html_body"):
                return None
            return ChapterContent(**data)
        except Exception:
            return None

    def save_cover(self, content: bytes, ext: str = ".jpg") -> Path:
        ext = ext if ext.startswith(".") else f".{ext}"
        target = self.root / f"cover{ext}"
        target.write_bytes(content)
        return target

    def load_cover(self) -> tuple[bytes, str] | None:
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            candidate = self.root / f"cover{ext}"
            if candidate.exists():
                return candidate.read_bytes(), ext
        return None
