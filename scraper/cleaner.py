from __future__ import annotations

import copy
import html
import re

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

REMOVE_TAGS = {
    "script",
    "style",
    "noscript",
    "iframe",
    "form",
    "button",
    "input",
    "select",
    "textarea",
    "svg",
    "canvas",
    "nav",
    "footer",
    "aside",
    "ins",
    "audio",
    "video",
    "object",
    "embed",
}

JUNK_CLASS_ID_RE = re.compile(
    r"(?:^|[-_\s])("
    r"ads?|advert|adsense|ad-box|ad-container|banner|promo|sponsor|"
    r"share|sharedaddy|social|jp-relatedposts|related|"
    r"comment|comments|disqus|nav|navigation|pagination|chapter-nav|"
    r"prev-next|next-prev|donate|patreon|ko-fi|kofi|paypal|discord|"
    r"popup|modal|toast|cookie|watermark|anti-scrape|piracy|notice-box|"
    r"code-block|ai-viewport|ezoic|pubfuture|mgid|taboola|outbrain"
    r")(?:$|[-_\s])",
    re.IGNORECASE,
)

HIDDEN_STYLE_RE = re.compile(
    r"(display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*;|$)|font-size\s*:\s*0)",
    re.IGNORECASE,
)

BOILERPLATE_LINE_RE = re.compile(
    r"^(?:"
    r"(?:previous|next)\s+chapter|"
    r"(?:cap[íi]tulo\s+anterior|pr[óo]ximo\s+cap[íi]tulo)|"
    r"restore\s+scroll\s+position|"
    r"restaurar\s+posi[çc][ãa]o\s+de\s+rolagem|"
    r"share\s+(?:to|with)\s+your\s+friends|"
    r"compartilhe\s+com\s+seus\s+amigos|"
    r"(?:report|report\s+chapter|report\s+error|relat[óo]rio|denunciar|reportar)\s*\.?$|"
    r"read\s+(?:latest|more|free)\s+chapters?\s+at\b|"
    r"visit\s+\S+\s+for\s+(?:extra|more|latest)|"
    r"the\s+source\s+of\s+this\s+content\s+is\b|"
    r"this\s+(?:chapter|novel)\s+(?:is\s+)?(?:uploaded|hosted|stolen|pirated)\b|"
    r"if\s+you\s+find\s+any\s+errors?\b|"
    r"se\s+voc[êe]\s+encontrar\s+algum\s+erro\b|"
    r"please\s+(?:report|bookmark|support\s+us\s+on\s+patreon)|"
    r"tip\s*:\s*you\s+can\s+use\s+left\s*,?\s*right\s+(?:keyboard\s+)?keys\s+to\s+browse\b|"
    r"tap\s+the\s+middle\s+of\s+the\s+screen\s+to\s+reveal\s+reading\s+options\b|"
    r"dica\s*:\s*voc[êe]\s+pode\s+usar\s+as\s+teclas\s+de\s+seta|"
    r"leia\s+(?:mais|em)\s+https?://|"
    r"tradu[çc][ãa]o\s*:\s*.*revis[ãa]o\s*:$"
    r")",
    re.IGNORECASE,
)

ANTI_COPY_NOTICE_RE = re.compile(
    r"(?:"
    # EN: meta-reading warning mentioning Amazon/Kindle/paid store or piracy
    r"\bif\s+you(?:'re|\s+are)\s+reading\s+this\b.{0,120}\b(?:amazon|kindle|apple\s+books|google\s+play|kobo|audible|paid\s+site|any\s+other\s+site|for\s+sale|stolen|pirated)\b|"
    r"\bif\s+you\s+(?:found|find|bought|purchased|see)\s+this\s+(?:book|novel|story|chapter|work|content)\b.{0,120}\b(?:amazon|kindle|apple\s+books|google\s+play|kobo|audible|for\s+sale|paid\s+site|stolen|pirated)\b|"
    r"\b(?:please\s+)?report\s+(?:this|the)\s+(?:book|novel|story|listing|seller|chapter|work)\b.{0,120}\b(?:amazon|kindle|apple\s+books|google\s+play|kobo|stolen|pirated|plagiar|unauthorized|for\s+sale|paid\s+site|dmca)\b|"
    r"\b(?:stolen|pilfered|pirated|taken\s+without\s+permission|unauthorized\s+usage)\b.{0,120}\b(?:amazon|kindle|report)\b|"
    # PT-BR: aviso anti-cópia pedindo para denunciar/reportar se encontrado na Amazon/Kindle ou site de venda
    r"\bse\s+voc[êe]\s+(?:est[áa]\s+lendo|encontrou|encontrar|comprou|viu)\s+(?:isto|isso|este\s+livro|esta\s+(?:obra|hist[óo]ria|novel)|esse\s+(?:livro|cap[íi]tulo)|este\s+conte[úu]do)\b.{0,140}\b(?:amazon|kindle|apple\s+books|google\s+play|kobo|loja|venda|vendid[oa]|site\s+pago|outro\s+site|roubad[oa]|piratead[oa]|sem\s+autoriza[çc][ãa]o|denunci|report)\b|"
    r"\b(?:por\s+favor,?\s+)?(?:denuncie|reporte)\s+(?:este|esse|esta|essa|o|a)\s+(?:livro|obra|novel|hist[óo]ria|cap[íi]tulo|an[úu]ncio|vendedor)\b.{0,140}\b(?:amazon|kindle|venda|vendid[oa]|site\s+pago|roubad[oa]|piratead[oa]|pl[áa]gio|sem\s+autoriza[çc][ãa]o)\b|"
    r"\b(?:este|esse|esta|essa)?\s*(?:livro|obra|hist[óo]ria|conte[úu]do)\s+(?:foi\s+)?(?:roubad[oa]|piratead[oa]|copiad[oa])\b.{0,120}\b(?:amazon|kindle|denuncie|reporte)\b"
    r")",
    re.IGNORECASE,
)

DIALOGUE_START_CHARS = ('"', "“", "”", "‘", "«", "—", "–", "-")


def _is_anti_copy_notice(plain: str) -> bool:
    if len(plain) >= 360:
        return False
    stripped = plain.lstrip()
    if not stripped or stripped[0] in DIALOGUE_START_CHARS:
        return False
    return bool(ANTI_COPY_NOTICE_RE.search(stripped))


ALLOWED_INLINE_TAGS = {"em", "i", "strong", "b", "u", "s", "del", "sup", "sub", "code", "br"}


def _normalize_text(text: str) -> str:
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    text = re.sub(r"[ \t\r\n]+", " ", text)
    return text.strip()


def _is_hidden_tag(tag: Tag) -> bool:
    if tag.has_attr("hidden"):
        return True
    style = tag.get("style")
    if isinstance(style, str) and HIDDEN_STYLE_RE.search(style):
        return True
    aria_hidden = tag.get("aria-hidden")
    if isinstance(aria_hidden, str) and aria_hidden.lower() == "true":
        return True
    return False


def _is_junk_tag(tag: Tag) -> bool:
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = [classes]
    tag_id = tag.get("id") or ""
    combined = " ".join([*classes, str(tag_id)]).strip()
    if combined and JUNK_CLASS_ID_RE.search(combined):
        return True
    return False


def _sanitize_inline_html(element: Tag) -> str:
    """Serialize inline content keeping only clean book formatting tags."""
    parts: list[str] = []
    for child in element.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            txt = str(child).replace("\xa0", " ").replace("\u200b", "")
            parts.append(html.escape(txt))
        elif isinstance(child, Tag):
            name = child.name.lower()
            if name in REMOVE_TAGS or _is_hidden_tag(child):
                continue
            if name == "br":
                parts.append("<br/>")
            elif name in ALLOWED_INLINE_TAGS:
                inner = _sanitize_inline_html(child)
                if inner.strip():
                    mapped = {"i": "em", "b": "strong"}.get(name, name)
                    parts.append(f"<{mapped}>{inner}</{mapped}>")
            else:
                parts.append(_sanitize_inline_html(child))
    result = "".join(parts)
    result = re.sub(r"[ \t]+", " ", result)
    return result.strip()


def _sanitize_table(table: Tag) -> str:
    """Keep simple clean tables (useful for LitRPG status screens)."""
    rows_html: list[str] = []
    for tr in table.find_all("tr"):
        cells: list[str] = []
        for cell in tr.find_all(["th", "td"], recursive=False):
            tag_name = cell.name.lower()
            inner = _sanitize_inline_html(cell)
            cells.append(f"<{tag_name}>{inner}</{tag_name}>")
        if cells:
            rows_html.append(f"<tr>{''.join(cells)}</tr>")
    if not rows_html:
        return ""
    return f"<table>{''.join(rows_html)}</table>"


def _split_br_blocks(container: Tag) -> list[str]:
    """Split a container that uses <br> tags instead of <p> into clean paragraphs."""
    chunks: list[str] = []
    current: list[str] = []

    def flush() -> None:
        joined = "".join(current).strip()
        joined = re.sub(r"\s+", " ", joined)
        if joined:
            chunks.append(joined)
        current.clear()

    for child in container.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            txt = str(child).replace("\xa0", " ").replace("\u200b", "")
            for line in txt.splitlines():
                if line.strip():
                    current.append(html.escape(line.strip()) + " ")
        elif isinstance(child, Tag):
            name = child.name.lower()
            if name == "br":
                flush()
            elif name in ALLOWED_INLINE_TAGS:
                inner = _sanitize_inline_html(child)
                if inner:
                    mapped = {"i": "em", "b": "strong"}.get(name, name)
                    current.append(f"<{mapped}>{inner}</{mapped}> ")
            else:
                inner = _sanitize_inline_html(child)
                if inner:
                    current.append(inner + " ")
    flush()
    return [f"<p>{chunk}</p>" for chunk in chunks if chunk]


def _titles_match(text_a: str, text_b: str) -> bool:
    """Compare chapter titles ignoring minor separator differences like ':' vs '-'."""
    a = re.sub(r"[\s:\-–—]+", " ", _normalize_text(text_a).lower()).strip()
    b = re.sub(r"[\s:\-–—]+", " ", _normalize_text(text_b).lower()).strip()
    return bool(a and b and a == b)


def _filter_cleaned_blocks(blocks: list[str], chapter_title: str = "") -> list[str]:
    """Remove boilerplate lines and leading duplicate chapter titles from serialized XHTML blocks."""
    cleaned_blocks: list[str] = []
    for block in blocks:
        if block == "<hr/>":
            if cleaned_blocks and cleaned_blocks[-1] != "<hr/>":
                cleaned_blocks.append(block)
            continue

        plain = _normalize_text(BeautifulSoup(block, "lxml").get_text(" "))
        if not plain:
            continue
        if BOILERPLATE_LINE_RE.search(plain) and len(plain) < 260:
            continue
        if _is_anti_copy_notice(plain):
            continue
        if not cleaned_blocks and chapter_title and _titles_match(plain, chapter_title):
            continue
        cleaned_blocks.append(block)

    while cleaned_blocks and cleaned_blocks[-1] == "<hr/>":
        cleaned_blocks.pop()
    return cleaned_blocks


def strip_boilerplate_html(html_body: str, chapter_title: str = "") -> str:
    """Apply boilerplate and duplicate-title filtering to already-cleaned/cached chapter HTML."""
    if not html_body or not html_body.strip():
        return ""
    soup = BeautifulSoup(html_body, "lxml")
    root = soup.body if soup.body else soup
    blocks: list[str] = []
    for child in root.children:
        if isinstance(child, Tag):
            if child.name.lower() == "hr":
                blocks.append("<hr/>")
            else:
                blocks.append(str(child))
    if not blocks:
        return html_body.strip()
    return "\n".join(_filter_cleaned_blocks(blocks, chapter_title=chapter_title))


def clean_chapter_html(container: Tag, chapter_title: str = "") -> str:
    """Clean raw scraped chapter container into clean XHTML blocks for EPUB."""
    root = copy.copy(container)
    # Deep-parse copy so we don't mutate caller's soup
    soup = BeautifulSoup(str(root), "lxml")
    body_root = soup.find()
    if body_root is None:
        return ""
    # lxml wraps fragments in <html><body>...
    if body_root.name == "html" and body_root.body:
        children = [c for c in body_root.body.children if isinstance(c, Tag)]
        body_root = children[0] if len(children) == 1 else body_root.body

    for comment in body_root.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()

    for tag in list(body_root.find_all(True)):
        if tag.attrs is None:
            continue
        if tag.name.lower() in REMOVE_TAGS or _is_hidden_tag(tag) or _is_junk_tag(tag):
            tag.decompose()

    blocks: list[str] = []
    block_tags = {"p", "h1", "h2", "h3", "h4", "blockquote", "hr", "table", "ul", "ol"}

    def walk(node: Tag) -> None:
        has_block_children = any(
            isinstance(ch, Tag) and (ch.name.lower() in block_tags or ch.find(block_tags))
            for ch in node.children
        )

        if not has_block_children:
            # Handle <div> or container with text separated by <br>
            if node.find("br"):
                blocks.extend(_split_br_blocks(node))
            else:
                inner = _sanitize_inline_html(node)
                if inner:
                    blocks.append(f"<p>{inner}</p>")
            return

        inline_buf: list[str] = []

        def flush_inline() -> None:
            joined = re.sub(r"\s+", " ", "".join(inline_buf)).strip()
            if joined:
                blocks.append(f"<p>{joined}</p>")
            inline_buf.clear()

        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                txt = _normalize_text(str(child))
                if txt:
                    inline_buf.append(html.escape(txt) + " ")
                continue
            if not isinstance(child, Tag):
                continue

            name = child.name.lower()
            if name == "hr":
                flush_inline()
                blocks.append("<hr/>")
            elif name == "p":
                flush_inline()
                # Some sites put <br><br> inside a single <p>
                if len(child.find_all("br")) >= 2:
                    blocks.extend(_split_br_blocks(child))
                else:
                    inner = _sanitize_inline_html(child)
                    if inner:
                        blocks.append(f"<p>{inner}</p>")
            elif name in {"h1", "h2", "h3", "h4"}:
                flush_inline()
                inner = _sanitize_inline_html(child)
                if inner:
                    blocks.append(f"<h3>{inner}</h3>")
            elif name == "blockquote":
                flush_inline()
                inner = _sanitize_inline_html(child)
                if inner:
                    blocks.append(f"<blockquote><p>{inner}</p></blockquote>")
            elif name == "table":
                flush_inline()
                tbl = _sanitize_table(child)
                if tbl:
                    blocks.append(tbl)
            elif name in {"ul", "ol"}:
                flush_inline()
                items = []
                for li in child.find_all("li", recursive=False):
                    inner = _sanitize_inline_html(li)
                    if inner:
                        items.append(f"<li>{inner}</li>")
                if items:
                    blocks.append(f"<{name}>{''.join(items)}</{name}>")
            elif name in {"div", "section", "article", "main"}:
                flush_inline()
                walk(child)
            elif name == "br":
                flush_inline()
            else:
                inner = _sanitize_inline_html(child)
                if inner:
                    inline_buf.append(inner + " ")

        flush_inline()

    walk(body_root)

    cleaned_blocks = _filter_cleaned_blocks(blocks, chapter_title=chapter_title)
    return "\n".join(cleaned_blocks)
