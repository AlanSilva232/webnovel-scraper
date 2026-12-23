from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


@dataclass
class ChapterRef:
    index: int
    title: str
    url: str


@dataclass
class ChapterContent:
    index: int
    title: str
    url: str
    html_body: str


@dataclass
class NovelInfo:
    url: str
    title: str
    author: str = "Desconhecido"
    description: str = ""
    cover_url: str | None = None
    language: str = "pt"
    source: str = "generic"
    chapters: list[ChapterRef] = field(default_factory=list)


def slugify(text: str, max_len: int = 80) -> str:
    """Create a filesystem-safe ASCII slug for cache folders."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()
    slug = slug[:max_len].strip("-")
    return slug or "novel"


def safe_filename(text: str, max_len: int = 100) -> str:
    """Create a readable Windows/POSIX-safe filename preserving accents."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].strip(" .")
    return cleaned or "Novel"
