from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from scraper.models import ChapterContent, ChapterRef, NovelInfo, slugify


class NovelCache:
    """Local JSON cache so interrupted downloads can resume immediately."""

    def __init__(self, novel_key: str, base_dir: Path | str = ".cache") -> None:
        self.root = Path(base_dir) / slugify(novel_key)
        self.chapters_dir = self.root / "chapters"
        self.chapters_dir.mkdir(parents=True, exist_ok=True)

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
