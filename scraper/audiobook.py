from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import edge_tts
from bs4 import BeautifulSoup, Tag
from ebooklib import ITEM_COVER, ITEM_DOCUMENT, ITEM_IMAGE, epub
from mutagen.id3 import APIC, ID3, TALB, TCON, TIT2, TPE1, TRCK, ID3NoHeaderError

from scraper.epub_builder import normalize_cover_to_jpeg
from scraper.models import ChapterContent, NovelInfo, safe_filename

DEFAULT_VOICE = "pt-BR-AntonioNeural"

VOICE_ALIASES: dict[str, str] = {
    "antonio": "pt-BR-AntonioNeural",
    "francisca": "pt-BR-FranciscaNeural",
    "thalita": "pt-BR-ThalitaMultilingualNeural",
    "andrew": "en-US-AndrewNeural",
    "ava": "en-US-AvaNeural",
    "brian": "en-US-BrianNeural",
    "aria": "en-US-AriaNeural",
}

DECORATIVE_LINE_RE = re.compile(r"^[\s*_\-=~•·●◆◇★☆✦✧+#/\\|<>]+$")
REPEATED_SYMBOL_RE = re.compile(r"([*_=~#]{2,}|-{3,})")


@dataclass
class AudiobookResult:
    generated: list[Path]
    skipped: list[Path]
    failed: list[tuple[int, str, str]]
    output_dir: Path


def resolve_voice(voice: str | None) -> str:
    if not voice or not voice.strip():
        return DEFAULT_VOICE
    cleaned = voice.strip()
    return VOICE_ALIASES.get(cleaned.lower(), cleaned)


def normalize_rate(rate: str | None) -> str:
    """Normalize speech speed such as '+15%', '-10%', '1.2x', or '0%' to Edge TTS format."""
    if not rate or not rate.strip():
        return "+0%"
    val = rate.strip().lower()
    if val.endswith("x"):
        try:
            mult = float(val[:-1])
            pct = round((mult - 1.0) * 100)
            pct = max(-50, min(100, pct))
            return f"{pct:+d}%"
        except ValueError:
            return "+0%"
    m = re.fullmatch(r"([+-]?)(\d{1,3})%?", val)
    if m:
        sign = m.group(1) or "+"
        num = int(m.group(2))
        return f"{sign}{num}%"
    return "+0%"


def html_to_speech_text(html_body: str, title: str = "") -> str:
    """Convert chapter HTML into clean, natural-sounding text for TTS narration."""
    soup = BeautifulSoup(html_body or "", "lxml")
    root = soup.body if soup.body else soup

    paragraphs: list[str] = []

    for child in root.children:
        if not isinstance(child, Tag):
            txt = re.sub(r"\s+", " ", str(child)).strip()
            if txt and not DECORATIVE_LINE_RE.match(txt):
                paragraphs.append(txt)
            continue

        name = child.name.lower()
        if name == "hr":
            continue
        if name == "table":
            for tr in child.find_all("tr"):
                cells = [
                    re.sub(r"\s+", " ", c.get_text(" ")).strip()
                    for c in tr.find_all(["th", "td"], recursive=False)
                ]
                cells = [c for c in cells if c]
                if not cells:
                    continue
                if len(cells) == 2:
                    paragraphs.append(f"{cells[0]}: {cells[1]}.")
                else:
                    paragraphs.append(", ".join(cells) + ".")
            continue
        if name in ("ul", "ol"):
            for li in child.find_all("li", recursive=False):
                txt = re.sub(r"\s+", " ", li.get_text(" ")).strip()
                if txt and not DECORATIVE_LINE_RE.match(txt):
                    paragraphs.append(txt)
            continue

        txt = re.sub(r"\s+", " ", child.get_text(" ")).strip()
        if not txt or DECORATIVE_LINE_RE.match(txt):
            continue
        txt = REPEATED_SYMBOL_RE.sub(" ", txt)
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt:
            paragraphs.append(txt)

    clean_title = re.sub(r"\s+", " ", title or "").strip()
    if clean_title:
        first_norm = paragraphs[0].lower() if paragraphs else ""
        if clean_title.lower() != first_norm:
            spoken_title = clean_title if clean_title.endswith((".", "!", "?")) else f"{clean_title}."
            paragraphs.insert(0, spoken_title)

    return "\n\n".join(paragraphs).strip()


def tag_mp3(
    mp3_path: Path,
    title: str,
    author: str,
    album: str,
    track_num: int,
    total_tracks: int,
    cover_jpeg: bytes | None = None,
) -> None:
    """Write ID3v2.3 metadata and embedded cover art so audiobook players sort chapters cleanly."""
    try:
        tags = ID3(str(mp3_path))
    except ID3NoHeaderError:
        tags = ID3()

    tags.add(TIT2(encoding=3, text=title))
    tags.add(TPE1(encoding=3, text=author or "Desconhecido"))
    tags.add(TALB(encoding=3, text=album))
    tags.add(TRCK(encoding=3, text=f"{track_num}/{total_tracks}"))
    tags.add(TCON(encoding=3, text="Audiobook"))
    if cover_jpeg:
        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # Front cover
                desc="Cover",
                data=cover_jpeg,
            )
        )
    tags.save(str(mp3_path), v2_version=3)


async def _synthesize_edge(text: str, voice: str, rate: str, dest: Path) -> None:
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(dest))


async def _generate_all_async(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    output_dir: Path,
    chapters_per_volume: int,
    voice: str,
    rate: str,
    cover_jpeg: bytes | None,
    concurrency: int,
    force: bool,
    max_retries: int,
    on_progress: Callable[[ChapterContent, str, str], None] | None,
    synthesizer: Callable[[str, str, str, Path], Awaitable[None]],
) -> AudiobookResult:
    ordered = sorted(chapters, key=lambda c: c.index)
    novel_folder_name = safe_filename(novel.title, max_len=80)
    audio_root = output_dir / novel_folder_name / "Audiobook"
    audio_root.mkdir(parents=True, exist_ok=True)

    max_index = max(c.index for c in ordered)
    pad = max(3, len(str(max_index)))
    total_vols_est = max(1, math.ceil(max_index / chapters_per_volume))
    vol_pad = max(2, len(str(total_vols_est)))

    buckets: dict[int, list[ChapterContent]] = {}
    for ch in ordered:
        vnum = ((ch.index - 1) // chapters_per_volume) + 1
        buckets.setdefault(vnum, []).append(ch)

    generated: list[Path] = []
    skipped: list[Path] = []
    failed: list[tuple[int, str, str]] = []

    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def process_one(
        ch: ChapterContent,
        vol_num: int,
        vol_dir: Path,
        album_name: str,
        track_in_vol: int,
        total_in_vol: int,
    ) -> None:
        safe_title = safe_filename(ch.title, max_len=65)
        filename = f"{ch.index:0{pad}d} - {safe_title}.mp3"
        out_path = vol_dir / filename

        if not force and out_path.exists() and out_path.stat().st_size > 0:
            skipped.append(out_path)
            if on_progress:
                on_progress(ch, "skipped", str(out_path))
            return

        speech_text = html_to_speech_text(ch.html_body, title=ch.title)
        if not speech_text:
            failed.append((ch.index, ch.title, "Texto vazio para narração"))
            if on_progress:
                on_progress(ch, "failed", "Texto vazio para narração")
            return

        tmp_path = out_path.with_suffix(".mp3.tmp")
        last_err: Exception | None = None

        async with semaphore:
            for attempt in range(1, max_retries + 1):
                try:
                    await synthesizer(speech_text, voice, rate, tmp_path)
                    if not tmp_path.exists() or tmp_path.stat().st_size == 0:
                        raise RuntimeError("Arquivo MP3 gerado vazio")
                    try:
                        tag_mp3(
                            mp3_path=tmp_path,
                            title=ch.title,
                            author=novel.author,
                            album=album_name,
                            track_num=track_in_vol,
                            total_tracks=total_in_vol,
                            cover_jpeg=cover_jpeg,
                        )
                    except Exception:
                        # Non-fatal if tagging fails on a custom test stub
                        pass
                    tmp_path.replace(out_path)
                    generated.append(out_path)
                    if on_progress:
                        on_progress(ch, "ok", str(out_path))
                    return
                except Exception as exc:
                    last_err = exc
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass
                    if attempt < max_retries:
                        await asyncio.sleep(min(2.0 * attempt, 8.0))

        err_msg = str(last_err or "Erro desconhecido")
        failed.append((ch.index, ch.title, err_msg))
        if on_progress:
            on_progress(ch, "failed", err_msg)

    tasks: list[Awaitable[None]] = []
    for vol_num in sorted(buckets):
        vol_chs = buckets[vol_num]
        first_idx = vol_chs[0].index
        last_idx = vol_chs[-1].index
        vol_folder = f"Vol. {vol_num:0{vol_pad}d} (Cap. {first_idx:0{pad}d}-{last_idx:0{pad}d})"
        vol_dir = audio_root / vol_folder
        vol_dir.mkdir(parents=True, exist_ok=True)
        album_name = f"{novel.title} - Vol. {vol_num:0{vol_pad}d}"

        for pos, ch in enumerate(vol_chs, start=1):
            tasks.append(process_one(ch, vol_num, vol_dir, album_name, pos, len(vol_chs)))

    await asyncio.gather(*tasks)

    generated.sort()
    skipped.sort()
    failed.sort(key=lambda item: item[0])
    return AudiobookResult(
        generated=generated,
        skipped=skipped,
        failed=failed,
        output_dir=audio_root,
    )


def generate_audiobook_volumes(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    output_dir: Path | str = "output",
    chapters_per_volume: int = 100,
    voice: str = DEFAULT_VOICE,
    rate: str = "+0%",
    cover_bytes: bytes | None = None,
    concurrency: int = 3,
    force: bool = False,
    max_retries: int = 3,
    on_progress: Callable[[ChapterContent, str, str], None] | None = None,
    _synthesizer: Callable[[str, str, str, Path], Awaitable[None]] | None = None,
) -> AudiobookResult:
    """Generate 1 MP3 per chapter organized in volume folders (default 100 chapters per volume)."""
    if not chapters:
        out_root = Path(output_dir) / safe_filename(novel.title, max_len=80) / "Audiobook"
        return AudiobookResult(generated=[], skipped=[], failed=[], output_dir=out_root)

    resolved_voice = resolve_voice(voice)
    resolved_rate = normalize_rate(rate)
    cover_jpeg = normalize_cover_to_jpeg(cover_bytes) if cover_bytes else None
    synth = _synthesizer or _synthesize_edge

    return asyncio.run(
        _generate_all_async(
            novel=novel,
            chapters=chapters,
            output_dir=Path(output_dir),
            chapters_per_volume=chapters_per_volume,
            voice=resolved_voice,
            rate=resolved_rate,
            cover_jpeg=cover_jpeg,
            concurrency=concurrency,
            force=force,
            max_retries=max_retries,
            on_progress=on_progress,
            synthesizer=synth,
        )
    )


def load_chapters_from_epub(epub_path: Path) -> tuple[NovelInfo, list[ChapterContent], bytes | None]:
    """Read an existing EPUB file and extract its metadata, cover, and chapters for TTS."""
    book = epub.read_epub(str(epub_path))

    title_meta = book.get_metadata("DC", "title")
    raw_title = title_meta[0][0] if title_meta else epub_path.stem
    # Strip trailing " - Vol. XX (Cap. ...)" if it came from our EPUB builder
    clean_title = re.sub(r"\s*-\s*Vol\.\s*\d+\s*\(Cap\..*?\)\s*$", "", raw_title, flags=re.I).strip() or raw_title

    author_meta = book.get_metadata("DC", "creator")
    author = author_meta[0][0] if author_meta else "Desconhecido"

    lang_meta = book.get_metadata("DC", "language")
    lang = lang_meta[0][0] if lang_meta else "pt"

    cover_bytes: bytes | None = None
    for item in book.get_items_of_type(ITEM_COVER):
        cover_bytes = item.get_content()
        break
    if cover_bytes is None:
        for item in book.get_items_of_type(ITEM_IMAGE):
            if "cover" in item.get_name().lower():
                cover_bytes = item.get_content()
                break

    # Follow spine order so chapters stay strictly in reading order
    items_by_id = {item.get_id(): item for item in book.get_items_of_type(ITEM_DOCUMENT)}
    chapters: list[ChapterContent] = []
    fallback_idx = 0

    for spine_id, _ in book.spine:
        item = items_by_id.get(spine_id)
        if item is None:
            continue
        name = item.get_name().lower()
        if any(skip in name for skip in ("cover", "nav", "toc", "title.xhtml")):
            continue

        soup = BeautifulSoup(item.get_content(), "lxml")
        body = soup.body
        if body is None:
            continue

        heading = body.find(["h1", "h2"])
        ch_title = re.sub(r"\s+", " ", heading.get_text(" ")).strip() if heading else item.title or ""
        if heading:
            heading.decompose()

        body_html = "".join(str(c) for c in body.children).strip()
        if not body_html:
            continue

        # Try to preserve original chapter index from chap_00001.xhtml
        m = re.search(r"chap_(\d+)", name)
        fallback_idx += 1
        ch_index = int(m.group(1)) if m else fallback_idx

        chapters.append(
            ChapterContent(
                index=ch_index,
                title=ch_title or f"Capítulo {ch_index}",
                url=str(epub_path),
                html_body=body_html,
            )
        )

    novel = NovelInfo(
        url=str(epub_path),
        title=clean_title,
        author=author,
        language=lang,
        source="epub",
    )
    return novel, chapters, cover_bytes


def list_microsoft_voices(prefix: str = "pt-") -> list[dict[str, str]]:
    """Return available Microsoft neural voices filtered by locale prefix (e.g. 'pt-')."""
    voices = asyncio.run(edge_tts.list_voices())
    prefix_low = prefix.lower()
    return [
        {
            "ShortName": v.get("ShortName", ""),
            "Gender": v.get("Gender", ""),
            "Locale": v.get("Locale", ""),
        }
        for v in voices
        if not prefix_low or str(v.get("Locale", "")).lower().startswith(prefix_low)
    ]
