from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path

from bs4 import BeautifulSoup

from scraper.cleaner import strip_boilerplate_html
from scraper.models import ChapterContent, NovelInfo, safe_filename, slugify

READER_CSS = """
:root {
  color-scheme: dark light;
  --bg: #15171c;
  --surface: #1e222a;
  --text: #dce1ea;
  --muted: #98a2b3;
  --accent: #7aa2f7;
  --border: #2c3240;
}

@media (prefers-color-scheme: light) {
  :root {
    --bg: #faf8f4;
    --surface: #f1ede4;
    --text: #22252a;
    --muted: #5c6470;
    --accent: #2457c5;
    --border: #dcd5c8;
  }
}

* {
  box-sizing: border-box;
}

html {
  scroll-behavior: smooth;
}

body {
  margin: 0;
  padding: 2rem 1.25rem 5rem;
  background: var(--bg);
  color: var(--text);
  font-family: Georgia, "Palatino Linotype", "Book Antiqua", serif;
  font-size: 1.18rem;
  line-height: 1.8;
  -webkit-font-smoothing: antialiased;
}

.reader-shell {
  max-width: 720px;
  margin: 0 auto;
}

.book-header {
  padding-bottom: 1.75rem;
  margin-bottom: 2.5rem;
  border-bottom: 1px solid var(--border);
}

.book-header h1 {
  margin: 0 0 0.4rem;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 1.9rem;
  line-height: 1.25;
}

.book-meta {
  margin: 0 0 1rem;
  color: var(--muted);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 0.95rem;
}

.resume-link {
  display: inline-block;
  margin: 0.25rem 0 1rem;
  padding: 0.45rem 0.85rem;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--accent);
  text-decoration: none;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 0.92rem;
}

.resume-link:hover {
  text-decoration: underline;
}

.toc-box {
  margin-top: 0.75rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 0.95rem;
}

.toc-box summary {
  cursor: pointer;
  padding: 0.7rem 1rem;
  font-weight: 600;
  list-style-position: inside;
}

.toc-list {
  margin: 0;
  padding: 0.25rem 1.25rem 1rem 2.25rem;
  max-height: 55vh;
  overflow-y: auto;
}

.toc-list li {
  margin: 0.3rem 0;
}

.toc-list a {
  color: var(--accent);
  text-decoration: none;
}

.toc-list a:hover {
  text-decoration: underline;
}

article.chapter {
  padding-top: 1.5rem;
  margin-bottom: 4rem;
  border-bottom: 1px solid var(--border);
  padding-bottom: 3rem;
}

article.chapter:last-child {
  border-bottom: none;
}

article.chapter h2 {
  margin: 0 0 1.5rem;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 1.45rem;
  line-height: 1.3;
}

article.chapter h3 {
  margin: 1.5rem 0 0.75rem;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 1.15rem;
}

article.chapter p {
  margin: 0 0 1.05em;
  text-align: left;
}

article.chapter blockquote {
  margin: 1.25rem 0;
  padding: 0.4rem 0 0.4rem 1.1rem;
  border-left: 3px solid var(--accent);
  color: var(--muted);
  font-style: italic;
}

article.chapter hr {
  border: none;
  border-top: 1px solid var(--border);
  margin: 2rem 25%;
}

article.chapter table {
  width: 100%;
  border-collapse: collapse;
  margin: 1.25rem 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 0.94rem;
}

article.chapter th,
article.chapter td {
  border: 1px solid var(--border);
  padding: 0.5rem 0.7rem;
  text-align: left;
}

article.chapter th {
  background: var(--surface);
}
""".strip()


def _reader_script(storage_key: str) -> str:
    key_json = json.dumps(storage_key)
    return f"""
(function () {{
  var STORAGE_KEY = {key_json};
  var resumeEl = document.getElementById("resume-link");
  var articles = Array.prototype.slice.call(document.querySelectorAll("main > article[id]"));
  if (!articles.length) return;

  function saveProgress(article) {{
    if (!article || !article.id) return;
    var heading = article.querySelector("h2");
    var label = heading ? heading.textContent.trim() : article.id;
    try {{
      localStorage.setItem(STORAGE_KEY, JSON.stringify({{ id: article.id, title: label }}));
    }} catch (e) {{}}
    if (window.location.hash !== "#" + article.id && history.replaceState) {{
      try {{
        history.replaceState(null, "", "#" + article.id);
      }} catch (e) {{}}
    }}
  }}

  function showResumeLink() {{
    if (!resumeEl) return;
    try {{
      var raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      var saved = JSON.parse(raw);
      if (!saved || !saved.id || !document.getElementById(saved.id)) return;
      resumeEl.href = "#" + saved.id;
      resumeEl.textContent = "Continuar de onde parei: " + (saved.title || saved.id);
      resumeEl.hidden = false;
    }} catch (e) {{}}
  }}

  showResumeLink();

  window.addEventListener("hashchange", function () {{
    var targetId = window.location.hash.replace(/^#/, "");
    var target = targetId ? document.getElementById(targetId) : null;
    if (target && target.tagName === "ARTICLE") {{
      saveProgress(target);
      showResumeLink();
    }}
  }});

  if ("IntersectionObserver" in window) {{
    var observer = new IntersectionObserver(
      function (entries) {{
        for (var i = 0; i < entries.length; i++) {{
          if (entries[i].isIntersecting) {{
            saveProgress(entries[i].target);
            break;
          }}
        }}
      }},
      {{ rootMargin: "0px 0px -75% 0px", threshold: 0.01 }}
    );
    articles.forEach(function (art) {{ observer.observe(art); }});
  }}
}})();
""".strip()


def _html_lang_code(language: str | None) -> str:
    lang = (language or "pt").strip().lower()
    if lang.startswith("pt"):
        return "pt-BR"
    if lang.startswith("en"):
        return "en"
    return lang or "pt-BR"


def build_volume_html(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    volume_num: int,
    output_path: Path,
) -> Path:
    """Write a single self-contained, static, semantic HTML volume for Edge Read Aloud."""
    if not chapters:
        raise ValueError("Nenhum capítulo fornecido para gerar o HTML.")

    start_cap = chapters[0].index
    end_cap = chapters[-1].index
    lang_attr = _html_lang_code(novel.language)

    esc_novel_title = html.escape(novel.title)
    esc_author = html.escape(novel.author or "Desconhecido")
    vol_subtitle = f"Volume {volume_num:02d} (Cap. {start_cap}–{end_cap})"
    page_title = f"{novel.title} — {vol_subtitle}"

    toc_items: list[str] = []
    articles: list[str] = []

    for ch in chapters:
        anchor_id = f"cap-{ch.index}"
        esc_ch_title = html.escape(ch.title)
        body = strip_boilerplate_html(ch.html_body, chapter_title=ch.title) or "<p><em>(Conteúdo indisponível)</em></p>"
        toc_items.append(f'          <li><a href="#{anchor_id}">{esc_ch_title}</a></li>')
        articles.append(
            f'      <article class="chapter" id="{anchor_id}">\n'
            f"        <h2>{esc_ch_title}</h2>\n"
            f"        {body}\n"
            f"      </article>"
        )

    storage_key = f"webnovel-reader:{slugify(novel.url or novel.title)}:vol-{volume_num:02d}"
    script_js = _reader_script(storage_key)

    doc = (
        "<!DOCTYPE html>\n"
        f'<html lang="{html.escape(lang_attr)}">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{html.escape(page_title)}</title>\n"
        "  <style>\n"
        f"{READER_CSS}\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        '  <div class="reader-shell">\n'
        '    <header class="book-header">\n'
        f"      <h1>{esc_novel_title}</h1>\n"
        f'      <p class="book-meta">{html.escape(vol_subtitle)} &middot; {esc_author}</p>\n'
        f'      <a id="resume-link" class="resume-link" href="#cap-{start_cap}" hidden></a>\n'
        '      <details class="toc-box">\n'
        f"        <summary>Índice ({len(chapters)} capítulos)</summary>\n"
        '        <nav aria-label="Índice">\n'
        '          <ol class="toc-list">\n'
        + "\n".join(toc_items)
        + "\n          </ol>\n"
        "        </nav>\n"
        "      </details>\n"
        "    </header>\n"
        "    <main>\n"
        + "\n".join(articles)
        + "\n    </main>\n"
        "  </div>\n"
        "  <script>\n"
        f"{script_js}\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".html.tmp")
    tmp_path.write_text(doc, encoding="utf-8")
    tmp_path.replace(output_path)
    return output_path


def build_novel_html_volumes(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    output_dir: Path | str = "output",
    chapters_per_volume: int = 100,
) -> list[Path]:
    """Split chapters into volumes of `chapters_per_volume` and write one static HTML per volume."""
    if chapters_per_volume < 1:
        raise ValueError("chapters_per_volume deve ser >= 1")
    if not chapters:
        return []

    ordered = sorted(chapters, key=lambda c: c.index)
    novel_folder_name = safe_filename(novel.title, max_len=90)
    target_dir = Path(output_dir) / novel_folder_name / "Leitor"
    target_dir.mkdir(parents=True, exist_ok=True)

    max_index = max(c.index for c in ordered)
    pad = max(3, len(str(max_index)))
    total_vols_est = max(1, math.ceil(max_index / chapters_per_volume))
    vol_pad = max(2, len(str(total_vols_est)))

    buckets: dict[int, list[ChapterContent]] = {}
    for ch in ordered:
        vol_num = ((ch.index - 1) // chapters_per_volume) + 1
        buckets.setdefault(vol_num, []).append(ch)

    generated: list[Path] = []
    for vol_num in sorted(buckets):
        vol_chs = buckets[vol_num]
        first_idx = vol_chs[0].index
        last_idx = vol_chs[-1].index
        filename = f"Vol. {vol_num:0{vol_pad}d} (Cap. {first_idx:0{pad}d}-{last_idx:0{pad}d}).html"
        out_path = target_dir / filename
        build_volume_html(
            novel=novel,
            chapters=vol_chs,
            volume_num=vol_num,
            output_path=out_path,
        )
        generated.append(out_path)

    return generated


def load_chapters_from_html(html_path: Path) -> tuple[NovelInfo, list[ChapterContent]]:
    """Read a locally edited volume HTML back into NovelInfo + ChapterContent list (for EPUB export)."""
    raw = html_path.read_text(encoding="utf-8")
    soup = BeautifulSoup(raw, "lxml")

    html_tag = soup.find("html")
    lang_raw = str(html_tag.get("lang") or "pt-BR").lower() if html_tag else "pt-br"
    lang = "pt" if lang_raw.startswith("pt") else ("en" if lang_raw.startswith("en") else lang_raw)

    h1 = soup.select_one("header h1") or soup.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else html_path.parent.parent.name

    author = "Desconhecido"
    meta = soup.select_one("header .book-meta")
    if meta:
        meta_txt = meta.get_text(" ", strip=True)
        if "·" in meta_txt:
            author = meta_txt.split("·", 1)[1].strip() or author

    chapters: list[ChapterContent] = []
    main_el = soup.find("main") or soup
    fallback_idx = 0

    for art in main_el.find_all("article"):
        fallback_idx += 1
        art_id = str(art.get("id") or "")
        m = re.search(r"cap-(\d+)", art_id, re.IGNORECASE)
        ch_index = int(m.group(1)) if m else fallback_idx

        heading = art.find("h2")
        ch_title = heading.get_text(" ", strip=True) if heading else f"Capítulo {ch_index}"
        if heading:
            heading.decompose()

        body_html = "".join(str(c) for c in art.children).strip()
        body_html = strip_boilerplate_html(body_html, chapter_title=ch_title)
        chapters.append(
            ChapterContent(
                index=ch_index,
                title=ch_title,
                url=str(html_path),
                html_body=body_html,
            )
        )

    novel = NovelInfo(
        url=str(html_path),
        title=title,
        author=author,
        language=lang,
        source="html",
    )
    return novel, chapters

