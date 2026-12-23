from __future__ import annotations

import html
import io
import math
import uuid
from pathlib import Path

from ebooklib import epub
from PIL import Image

from scraper.cleaner import strip_boilerplate_html
from scraper.models import ChapterContent, NovelInfo, safe_filename

BOOK_CSS = """
body {
    font-family: Georgia, "Times New Roman", serif;
    line-height: 1.65;
    margin: 5% 6%;
}

h1, h2, h3 {
    font-family: "Helvetica Neue", Arial, sans-serif;
    line-height: 1.25;
    page-break-after: avoid;
}

h1.chapter-heading {
    font-size: 1.45em;
    text-align: center;
    margin-top: 1.5em;
    margin-bottom: 1.5em;
    padding-bottom: 0.4em;
    border-bottom: 1px solid currentColor;
    opacity: 0.9;
}

p {
    margin: 0 0 0.85em 0;
    text-indent: 1.2em;
    text-align: justify;
}

h1 + p, h2 + p, h3 + p, hr + p {
    text-indent: 0;
}

blockquote {
    margin: 1em 1.5em;
    padding-left: 0.9em;
    border-left: 3px solid currentColor;
    font-style: italic;
}

blockquote p {
    text-indent: 0;
}

hr {
    border: none;
    border-top: 1px solid currentColor;
    opacity: 0.35;
    margin: 1.6em 25%;
}

table {
    width: 100%;
    border-collapse: collapse;
    margin: 1em 0;
    font-size: 0.92em;
}

th, td {
    border: 1px solid currentColor;
    padding: 0.45em 0.6em;
    text-align: left;
}

.title-page {
    text-align: center;
    margin-top: 12%;
}

.title-page h1 {
    font-size: 1.9em;
    margin-bottom: 0.3em;
}

.title-page .volume-label {
    font-size: 1.15em;
    margin-bottom: 1em;
    opacity: 0.85;
}

.title-page .author {
    font-size: 1.05em;
    font-style: italic;
    margin-bottom: 2em;
}

.title-page .synopsis {
    text-align: left;
    margin-top: 1.5em;
    padding-top: 1em;
    border-top: 1px solid currentColor;
}

.title-page .synopsis p {
    text-indent: 0;
    text-align: left;
}
""".strip()


def normalize_cover_to_jpeg(raw_bytes: bytes, max_width: int = 1200) -> bytes | None:
    """Convert any cover image (including WebP/PNG) to e-reader-safe RGB JPEG."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode in ("RGBA", "LA", "P"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                converted = img.convert("RGBA")
                background.paste(converted, mask=converted.split()[-1])
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")

            if img.width > max_width:
                ratio = max_width / float(img.width)
                new_size = (max_width, max(1, int(img.height * ratio)))
                img = img.resize(new_size, Image.Resampling.LANCZOS)

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=88, optimize=True)
            return buf.getvalue()
    except Exception:
        return None


def _build_title_page_html(
    novel: NovelInfo,
    volume_num: int,
    start_cap: int,
    end_cap: int,
) -> str:
    esc_title = html.escape(novel.title)
    esc_author = html.escape(novel.author or "Desconhecido")
    vol_label = (
        f"Volume {volume_num} &mdash; Capítulos {start_cap} a {end_cap}"
        if novel.language == "pt"
        else f"Volume {volume_num} &mdash; Chapters {start_cap} to {end_cap}"
    )
    author_prefix = "Por" if novel.language == "pt" else "By"

    synopsis_html = ""
    if novel.description:
        paras = [
            f"<p>{html.escape(line.strip())}</p>"
            for line in novel.description.splitlines()
            if line.strip()
        ]
        if paras:
            heading = "Sinopse" if novel.language == "pt" else "Synopsis"
            synopsis_html = f'<div class="synopsis"><h3>{heading}</h3>{"".join(paras)}</div>'

    return (
        f'<div class="title-page">'
        f"<h1>{esc_title}</h1>"
        f'<p class="volume-label">{vol_label}</p>'
        f'<p class="author">{author_prefix} {esc_author}</p>'
        f"{synopsis_html}"
        f"</div>"
    )


def build_volume_epub(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    volume_num: int,
    output_path: Path,
    cover_bytes: bytes | None = None,
) -> Path:
    """Create a single EPUB file for a slice of chapters."""
    if not chapters:
        raise ValueError("Nenhum capítulo fornecido para gerar o EPUB.")

    start_cap = chapters[0].index
    end_cap = chapters[-1].index

    book = epub.EpubBook()
    book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'{novel.url}#vol-{volume_num}-{start_cap}-{end_cap}')}"
    book.set_identifier(book_id)
    book.set_title(f"{novel.title} - Vol. {volume_num:02d} (Cap. {start_cap}-{end_cap})")
    book.set_language(novel.language or "pt")
    book.add_author(novel.author or "Desconhecido")
    if novel.description:
        book.add_metadata("DC", "description", novel.description)

    # Series metadata so Calibre / Kobo / Moon+ Reader group volumes together
    book.add_metadata(None, "meta", "", {"name": "calibre:series", "content": novel.title})
    book.add_metadata(None, "meta", "", {"name": "calibre:series_index", "content": str(volume_num)})
    book.add_metadata(None, "meta", novel.title, {"property": "belongs-to-collection", "id": "series-id"})
    book.add_metadata(None, "meta", "series", {"refines": "#series-id", "property": "collection-type"})
    book.add_metadata(None, "meta", str(volume_num), {"refines": "#series-id", "property": "group-position"})

    # Stylesheet
    css_item = epub.EpubItem(
        uid="style_book",
        file_name="style/book.css",
        media_type="text/css",
        content=BOOK_CSS.encode("utf-8"),
    )
    book.add_item(css_item)

    # Cover
    has_cover = False
    if cover_bytes:
        jpeg_cover = normalize_cover_to_jpeg(cover_bytes)
        if jpeg_cover:
            book.set_cover("images/cover.jpg", jpeg_cover, create_page=True)
            has_cover = True

    # Title page
    title_page = epub.EpubHtml(
        title=f"Volume {volume_num}",
        file_name="title.xhtml",
        lang=novel.language or "pt",
    )
    title_page.content = _build_title_page_html(novel, volume_num, start_cap, end_cap)
    title_page.add_item(css_item)
    book.add_item(title_page)

    # Chapters
    epub_chapters: list[epub.EpubHtml] = []
    for ch in chapters:
        esc_ch_title = html.escape(ch.title)
        body = strip_boilerplate_html(ch.html_body, chapter_title=ch.title) or "<p><em>(Conteúdo indisponível)</em></p>"
        item = epub.EpubHtml(
            title=ch.title,
            file_name=f"chap_{ch.index:05d}.xhtml",
            lang=novel.language or "pt",
        )
        item.content = f'<h1 class="chapter-heading">{esc_ch_title}</h1>\n{body}'
        item.add_item(css_item)
        book.add_item(item)
        epub_chapters.append(item)

    # Navigation & spine
    book.toc = [title_page, *epub_chapters]
    book.add_item(epub.EpubNcx())
    nav = epub.EpubNav()
    nav.add_item(css_item)
    book.add_item(nav)

    spine: list[object] = []
    if has_cover:
        spine.append("cover")
    spine.extend([title_page, "nav", *epub_chapters])
    book.spine = spine

    output_path.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(output_path), book, {})
    return output_path


def build_novel_volumes(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    output_dir: Path | str = "output",
    chapters_per_volume: int = 100,
    cover_bytes: bytes | None = None,
) -> list[Path]:
    """Split chapters into volumes of `chapters_per_volume` and write one EPUB per volume."""
    if chapters_per_volume < 1:
        raise ValueError("chapters_per_volume deve ser >= 1")
    if not chapters:
        return []

    ordered = sorted(chapters, key=lambda c: c.index)
    novel_folder_name = safe_filename(novel.title, max_len=90)
    target_dir = Path(output_dir) / novel_folder_name
    target_dir.mkdir(parents=True, exist_ok=True)

    max_index = max(c.index for c in ordered)
    pad = max(3, len(str(max_index)))
    total_vols_est = max(1, math.ceil(max_index / chapters_per_volume))
    vol_pad = max(2, len(str(total_vols_est)))

    # Group by volume bucket based on chapter index so partial ranges keep consistent volume numbers
    buckets: dict[int, list[ChapterContent]] = {}
    for ch in ordered:
        vol_num = ((ch.index - 1) // chapters_per_volume) + 1
        buckets.setdefault(vol_num, []).append(ch)

    generated: list[Path] = []
    for vol_num in sorted(buckets):
        vol_chapters = buckets[vol_num]
        first_idx = vol_chapters[0].index
        last_idx = vol_chapters[-1].index
        filename = (
            f"{novel_folder_name} - Vol. {vol_num:0{vol_pad}d} "
            f"(Cap. {first_idx:0{pad}d}-{last_idx:0{pad}d}).epub"
        )
        out_path = target_dir / filename
        build_volume_epub(
            novel=novel,
            chapters=vol_chapters,
            volume_num=vol_num,
            output_path=out_path,
            cover_bytes=cover_bytes,
        )
        generated.append(out_path)

    return generated
