from __future__ import annotations

import io
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub
from PIL import Image

import atualizar
import baixar
import gerar_epub
import leitor
from scraper.adapters import detect_adapter
from scraper.adapters.base import make_soup
from scraper.audiobook import (
    generate_audiobook_volumes,
    html_to_speech_text,
    load_chapters_from_epub,
    normalize_rate,
    resolve_voice,
)
from scraper.cache import NovelCache, cache_key_from_url
from scraper.cleaner import clean_chapter_html
from scraper.epub_builder import build_novel_volumes
from scraper.html_builder import build_novel_html_volumes
from scraper.http_client import AdaptivePacer, BlockedError, FetchError, HttpClient
from scraper.models import ChapterContent, ChapterRef, NovelInfo
from scraper.translator import GeminiTranslator, GoogleWebTranslator, TranslationError, create_translator
from scraper.updater import (
    TrackedNovel,
    check_novel_update,
    discover_tracked_novels,
    volume_start_for_update,
)


class FakeHttp:
    def __init__(self, get_map: dict[str, str] | None = None, post_map: dict[str, str] | None = None):
        self.get_map = get_map or {}
        self.post_map = post_map or {}
        self.get_calls: list[str] = []

    def get(self, url: str, headers=None, params=None) -> str:
        self.get_calls.append(url)
        if url in self.get_map:
            return self.get_map[url]
        raise AssertionError(f"Unexpected GET {url}")

    def post(self, url: str, data=None, headers=None) -> str:
        if url in self.post_map:
            return self.post_map[url]
        raise AssertionError(f"Unexpected POST {url}")

    def get_bytes(self, url: str, headers=None) -> tuple[bytes, str]:
        img = Image.new("RGBA", (400, 600), (40, 80, 140, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), "image/png"

    def close(self) -> None:
        pass


def test_clean_chapter_html_strips_junk_and_preserves_formatting():
    raw = """
    <div id="chapter-content">
        <p>Capítulo 1: O Início</p>
        <div class="ad-box">Compre agora!</div>
        <script>alert('x')</script>
        <p style="display:none">Texto escondido anti-bot</p>
        <p>Era uma noite <em>escura</em> e <strong>tempestuosa</strong>.</p>
        <p>Read latest chapters at fakepirate.com</p>
        <blockquote><p>Uma citação importante.</p></blockquote>
        <table><tr><th>Status</th><th>Valor</th></tr><tr><td>Nível</td><td>10</td></tr></table>
        <p>Próximo Capítulo</p>
    </div>
    """
    soup = BeautifulSoup(raw, "lxml")
    cleaned = clean_chapter_html(soup.select_one("#chapter-content"), chapter_title="Capítulo 1: O Início")

    assert "Compre agora" not in cleaned
    assert "alert" not in cleaned
    assert "Texto escondido" not in cleaned
    assert "fakepirate" not in cleaned
    assert "Próximo Capítulo" not in cleaned
    # Duplicate chapter title at start removed
    assert "<p>Capítulo 1: O Início</p>" not in cleaned
    # Good book elements preserved
    assert "<em>escura</em>" in cleaned
    assert "<strong>tempestuosa</strong>" in cleaned
    assert "<blockquote><p>Uma citação importante.</p></blockquote>" in cleaned
    assert "<table><tr><th>Status</th><th>Valor</th></tr><tr><td>Nível</td><td>10</td></tr></table>" in cleaned


def test_clean_chapter_html_handles_br_separated_text():
    raw = """
    <div class="reading-content">
        Primeiro parágrafo.<br/><br/>
        Segundo parágrafo com <i>itálico</i>.<br/>
        Terceiro parágrafo.
    </div>
    """
    soup = BeautifulSoup(raw, "lxml")
    cleaned = clean_chapter_html(soup.select_one(".reading-content"))
    assert cleaned.count("<p>") == 3
    assert "<em>itálico</em>" in cleaned


def test_madara_adapter_detects_and_reverses_chapters():
    novel_url = "https://centralnovel.exemplo/novel/espada-celestial/"
    html = """
    <html lang="pt-BR">
      <body>
        <div class="post-title"><h1><span class="manga-title-badges">HOT</span>Espada Celestial</h1></div>
        <div class="summary_image"><img data-src="https://centralnovel.exemplo/capa.jpg" /></div>
        <div class="author-content"><a href="#">Autor Teste</a></div>
        <div class="summary__content"><p>Sinopse da história.</p></div>
        <ul>
          <li class="wp-manga-chapter"><a href="/novel/espada-celestial/cap-3/">Capítulo 3</a></li>
          <li class="wp-manga-chapter"><a href="/novel/espada-celestial/cap-2/">Capítulo 2</a></li>
          <li class="wp-manga-chapter"><a href="/novel/espada-celestial/cap-1/">Capítulo 1</a></li>
        </ul>
      </body>
    </html>
    """
    soup = make_soup(html)
    adapter = detect_adapter(novel_url, soup)
    assert adapter.name == "madara"

    novel = adapter.get_novel_info(novel_url, soup, FakeHttp())
    assert novel.title == "Espada Celestial"
    assert novel.author == "Autor Teste"
    assert novel.language == "pt"
    assert [c.title for c in novel.chapters] == ["Capítulo 1", "Capítulo 2", "Capítulo 3"]
    assert [c.index for c in novel.chapters] == [1, 2, 3]


def test_royalroad_adapter_script_chapters_and_hidden_watermark():
    url = "https://www.royalroad.com/fiction/12345/demo-story"
    novel_html = """
    <html>
      <head>
        <script>
          window.chapters = [
            {"title": "Chapter 1", "url": "/fiction/12345/demo-story/chapter/100/ch-1"},
            {"title": "Chapter 2", "url": "/fiction/12345/demo-story/chapter/101/ch-2"}
          ];
        </script>
      </head>
      <body>
        <div class="fic-title"><h1>Demo Story</h1><h4><a href="/profile/1">Jane Doe</a></h4></div>
        <div class="description"><div class="hidden-content">A cool story.</div></div>
      </body>
    </html>
    """
    ch_url = "https://www.royalroad.com/fiction/12345/demo-story/chapter/100/ch-1"
    chapter_html = """
    <html>
      <head><style>.cnHidden99 { display: none; speak: never; }</style></head>
      <body>
        <div class="fic-header"><h1>Chapter 1</h1></div>
        <div class="chapter-inner chapter-content">
          <p>Real opening line.</p>
          <p class="cnHidden99"><span>This fiction is stolen from RoyalRoad.</span></p>
          <p>Second real line.</p>
        </div>
      </body>
    </html>
    """
    http = FakeHttp(get_map={ch_url: chapter_html})
    soup = make_soup(novel_html)
    adapter = detect_adapter(url, soup)
    assert adapter.name == "royalroad"

    info = adapter.get_novel_info(url, soup, http)
    assert info.title == "Demo Story"
    assert len(info.chapters) == 2

    ch = adapter.get_chapter(info.chapters[0], http)
    assert "Real opening line." in ch.html_body
    assert "Second real line." in ch.html_body
    assert "stolen from RoyalRoad" not in ch.html_body


def test_novelfull_adapter_ajax_chapter_archive():
    url = "https://novelbin.me/novel-book/shadow-example"
    novel_html = """
    <html lang="en">
      <body>
        <h3 class="title">Shadow Example</h3>
        <div id="rating" data-novel-id="shadow-example"></div>
        <div class="books"><div class="book"><img src="/cover.jpg"/></div></div>
        <div class="info"><a href="/author/test">Guilty Author</a></div>
        <div class="desc-text">Dark fantasy tale.</div>
      </body>
    </html>
    """
    ajax_url = "https://novelbin.me/ajax/chapter-archive?novelId=shadow-example"
    ajax_html = """
    <ul class="list-chapter">
      <li><a href="/novel-book/shadow-example/chapter-1" title="Chapter 1: Awakening">Chapter 1</a></li>
      <li><a href="/novel-book/shadow-example/chapter-2" title="Chapter 2: Night">Chapter 2</a></li>
    </ul>
    """
    http = FakeHttp(get_map={ajax_url: ajax_html})
    soup = make_soup(novel_html)
    adapter = detect_adapter(url, soup)
    assert adapter.name == "novelfull"

    info = adapter.get_novel_info(url, soup, http)
    assert info.title == "Shadow Example"
    assert info.author == "Guilty Author"
    assert len(info.chapters) == 2
    assert info.chapters[0].title == "Chapter 1: Awakening"


def test_generic_adapter_clusters_chapters_and_extracts_body():
    url = "https://meublog.exemplo/obras/cronica"
    html = """
    <html lang="pt-BR">
      <body>
        <header><a href="/">Início</a><a href="/contato">Contato</a></header>
        <main>
          <h1>Crônica do Vento</h1>
          <div class="sinopse">Uma jornada pelo norte.</div>
          <ul>
            <li><a href="/obras/cronica/capitulo-1">Capítulo 1 - Partida</a></li>
            <li><a href="/obras/cronica/capitulo-2">Capítulo 2 - Estrada</a></li>
            <li><a href="/obras/cronica/capitulo-3">Capítulo 3 - Tempestade</a></li>
          </ul>
        </main>
      </body>
    </html>
    """
    ch_url = "https://meublog.exemplo/obras/cronica/capitulo-1"
    ch_html = """
    <html><body>
      <h1>Capítulo 1 - Partida</h1>
      <div class="texto-qualquer">
        <p>O vento soprava forte pelas montanhas congeladas enquanto o viajante ajustava seu manto.</p>
        <p>Ele sabia que a travessia levaria dias, mas não havia mais retorno possível para a aldeia.</p>
        <p>Com um suspiro profundo, deu o primeiro passo na trilha coberta de neve fresca.</p>
      </div>
    </body></html>
    """
    http = FakeHttp(get_map={ch_url: ch_html})
    soup = make_soup(html)
    adapter = detect_adapter(url, soup)
    assert adapter.name == "generic"

    info = adapter.get_novel_info(url, soup, http)
    assert len(info.chapters) == 3
    ch = adapter.get_chapter(info.chapters[0], http)
    assert "montanhas congeladas" in ch.html_body


def test_epub_builder_splits_into_volumes_of_100_and_valid_epub(tmp_path: Path):
    novel = NovelInfo(
        url="https://exemplo.com/novel/teste",
        title="A Lenda dos 235 Capítulos",
        author="Autor Brasileiro",
        description="Linha 1 da sinopse.\nLinha 2 da sinopse.",
        language="pt",
    )
    chapters = [
        ChapterContent(
            index=i,
            title=f"Capítulo {i}",
            url=f"https://exemplo.com/cap-{i}",
            html_body=f"<p>Conteúdo do capítulo {i} com acentuação: ação, coração, título.</p>",
        )
        for i in range(1, 236)
    ]

    # PNG cover to test JPEG conversion
    img = Image.new("RGBA", (500, 750), (30, 60, 120, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    cover_bytes = buf.getvalue()

    epubs = build_novel_volumes(
        novel=novel,
        chapters=chapters,
        output_dir=tmp_path,
        chapters_per_volume=100,
        cover_bytes=cover_bytes,
    )

    assert len(epubs) == 3
    assert epubs[0].name == "A Lenda dos 235 Capítulos - Vol. 01 (Cap. 001-100).epub"
    assert epubs[1].name == "A Lenda dos 235 Capítulos - Vol. 02 (Cap. 101-200).epub"
    assert epubs[2].name == "A Lenda dos 235 Capítulos - Vol. 03 (Cap. 201-235).epub"

    expected_counts = [100, 100, 35]
    for epub_path, expected_ch_count in zip(epubs, expected_counts):
        with zipfile.ZipFile(epub_path, "r") as zf:
            names = zf.namelist()
            assert "mimetype" in names
            assert "META-INF/container.xml" in names
            assert any(n.endswith("images/cover.jpg") for n in names)
            assert any(n.endswith("style/book.css") for n in names)

        book = epub.read_epub(str(epub_path))
        chap_docs = [
            item for item in book.get_items_of_type(ITEM_DOCUMENT) if item.get_name().startswith("chap_")
        ]
        assert len(chap_docs) == expected_ch_count


def test_cache_and_cli_end_to_end(tmp_path: Path, monkeypatch):
    novel_url = "https://exemplo.com/novel/mini"
    novel_html = """
    <html lang="pt-BR">
      <body>
        <div class="post-title"><h1>Mini Novel</h1></div>
        <div class="summary_image"><img src="/cover.png" /></div>
        <div class="author-content"><a href="#">Escritor</a></div>
        <div class="summary__content"><p>Resumo breve.</p></div>
        <ul>
          <li class="wp-manga-chapter"><a href="/cap-3">Capítulo 3</a></li>
          <li class="wp-manga-chapter"><a href="/cap-2">Capítulo 2</a></li>
          <li class="wp-manga-chapter"><a href="/cap-1">Capítulo 1</a></li>
        </ul>
      </body>
    </html>
    """
    pages = {novel_url: novel_html}
    for i in range(1, 4):
        pages[f"https://exemplo.com/cap-{i}"] = f"""
        <html><body>
          <h1>Capítulo {i}</h1>
          <div class="reading-content">
            <p>Texto completo do capítulo {i} com detalhes suficientes para passar na verificação de tamanho do extrator.</p>
          </div>
        </body></html>
        """

    fake_http = FakeHttp(get_map=pages)
    monkeypatch.setattr(baixar, "HttpClient", lambda delay=0.5: fake_http)
    monkeypatch.setattr(
        baixar,
        "NovelCache",
        lambda key, novel_url=None: NovelCache(key, base_dir=tmp_path / ".cache", novel_url=novel_url),
    )

    out_dir = tmp_path / "out"
    code = baixar.main([novel_url, "--por-volume", "2", "--epub", "--saida", str(out_dir)])
    assert code == 0

    generated_html = sorted((out_dir / "Mini Novel" / "Leitor").glob("*.html"))
    assert len(generated_html) == 2
    assert generated_html[0].name == "Vol. 01 (Cap. 001-002).html"
    assert generated_html[1].name == "Vol. 02 (Cap. 003-003).html"

    generated = sorted((out_dir / "Mini Novel").glob("*.epub"))
    assert len(generated) == 2
    assert "Vol. 01 (Cap. 001-002).epub" in generated[0].name
    assert "Vol. 02 (Cap. 003-003).epub" in generated[1].name

    # Second run should hit cache and only fetch the novel index page (1 GET call)
    fake_http.get_calls.clear()
    code2 = baixar.main([novel_url, "--por-volume", "2", "--saida", str(out_dir)])
    assert code2 == 0
    assert fake_http.get_calls == [novel_url]


def test_google_translator_batches_and_preserves_html_structure():
    calls: list[str] = []

    def fake_backend(text: str) -> str:
        calls.append(text)
        return "\n".join(f"PT:{line}" if line.strip() else "" for line in text.splitlines())

    tr = GoogleWebTranslator(delay=0, _backend=fake_backend)
    raw_html = (
        "<p>Hello world.</p>\n"
        "<p><em>Internal thought.</em></p>\n"
        "<hr/>\n"
        "<blockquote><p>A famous quote.</p></blockquote>\n"
        "<table><tr><th>Level</th><th>HP</th></tr><tr><td>5</td><td>100</td></tr></table>"
    )
    out = tr.translate_html(raw_html)
    # All blocks fit in a single batched call
    assert len(calls) == 1
    assert "<p>PT:Hello world.</p>" in out
    assert "<p><em>PT:Internal thought.</em></p>" in out
    assert "<hr/>" in out
    assert "<blockquote><p>PT:A famous quote.</p></blockquote>" in out
    assert "<table><tr><th>PT:Level</th><th>PT:HP</th></tr><tr><td>PT:5</td><td>PT:100</td></tr></table>" in out


def test_gemini_translator_requires_key_and_translates_html(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    try:
        GeminiTranslator(api_key="")
        assert False, "Expected TranslationError when API key is missing"
    except TranslationError:
        pass

    class FakeResp:
        status_code = 200

        def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "```html\n<p>Ele abriu a <em>porta</em> silenciosamente.</p>\n```"}
                            ]
                        }
                    }
                ]
            }

    class FakeSession:
        def __init__(self):
            self.last_url = ""
            self.last_headers = {}

        def post(self, url, json=None, headers=None, timeout=None):
            self.last_url = url
            self.last_headers = headers or {}
            assert "gemini-2.5-flash:generateContent" in url
            assert "super-secret-key" not in url
            assert "?key=" not in url
            assert self.last_headers.get("x-goog-api-key") == "super-secret-key"
            return FakeResp()

    session = FakeSession()
    tr = GeminiTranslator(api_key="super-secret-key", delay=0, _session=session)
    result = tr.translate_html("<p>He opened the <em>door</em> silently.</p>")
    assert result == "<p>Ele abriu a <em>porta</em> silenciosamente.</p>"

    # Ensure API key is redacted even if HTTP error body or network exception echoes it
    class ErrorResp:
        status_code = 400
        text = "Invalid request with key super-secret-key"

    class ErrorSession:
        def post(self, url, json=None, headers=None, timeout=None):
            return ErrorResp()

    tr_err = GeminiTranslator(api_key="super-secret-key", delay=0, max_retries=1, _session=ErrorSession())
    try:
        tr_err.translate_text("Hello")
        assert False, "Expected TranslationError on HTTP 400"
    except TranslationError as exc:
        assert "super-secret-key" not in str(exc)
        assert "[REDACTED]" in str(exc)

    class CrashSession:
        def post(self, url, json=None, headers=None, timeout=None):
            raise RuntimeError("Connection failed for super-secret-key")

    tr_crash = GeminiTranslator(api_key="super-secret-key", delay=0, max_retries=1, _session=CrashSession())
    try:
        tr_crash.translate_text("Hello")
        assert False, "Expected TranslationError on network failure"
    except TranslationError as exc:
        assert "super-secret-key" not in str(exc)
        assert "[REDACTED]" in str(exc)


def test_cli_auto_translates_english_novel_and_caches(tmp_path: Path, monkeypatch):
    en_url = "https://www.royalroad.com/fiction/999/dark-tower"
    novel_html = """
    <html lang="en">
      <head>
        <script>
          window.chapters = [
            {"title": "Chapter 1: Arrival", "url": "/fiction/999/dark-tower/chapter/1/arrival"},
            {"title": "Chapter 2: Departure", "url": "/fiction/999/dark-tower/chapter/2/departure"}
          ];
        </script>
      </head>
      <body>
        <div class="fic-title"><h1>Dark Tower</h1><h4><a href="/profile/1">John</a></h4></div>
        <div class="description"><div class="hidden-content">A hero climbs the tower in the dark.</div></div>
      </body>
    </html>
    """
    ch1_url = "https://www.royalroad.com/fiction/999/dark-tower/chapter/1/arrival"
    ch2_url = "https://www.royalroad.com/fiction/999/dark-tower/chapter/2/departure"
    pages = {
        en_url: novel_html,
        ch1_url: '<html><body><div class="fic-header"><h1>Chapter 1: Arrival</h1></div>'
                 '<div class="chapter-inner chapter-content"><p>The tower stood tall against the night sky.</p></div></body></html>',
        ch2_url: '<html><body><div class="fic-header"><h1>Chapter 2: Departure</h1></div>'
                 '<div class="chapter-inner chapter-content"><p>He left the tower at dawn with new resolve.</p></div></body></html>',
    }

    tr_calls: list[str] = []

    def fake_tr(text: str) -> str:
        tr_calls.append(text)
        return "\n".join(f"[PT] {line}" for line in text.splitlines())

    fake_http = FakeHttp(get_map=pages)
    monkeypatch.setattr(baixar, "HttpClient", lambda delay=0.5: fake_http)
    monkeypatch.setattr(
        baixar,
        "NovelCache",
        lambda key, novel_url=None: NovelCache(key, base_dir=tmp_path / ".cache", novel_url=novel_url),
    )
    monkeypatch.setattr(
        baixar,
        "create_translator",
        lambda **kwargs: GoogleWebTranslator(delay=0, _backend=fake_tr),
    )

    out_dir = tmp_path / "out_tr"
    code = baixar.main([en_url, "--epub", "--saida", str(out_dir)])
    assert code == 0

    epubs = list((out_dir / "Dark Tower").glob("*.epub"))
    assert len(epubs) == 1
    book = epub.read_epub(str(epubs[0]))
    assert book.get_metadata("DC", "language")[0][0] == "pt"

    chap_items = [
        item for item in book.get_items_of_type(ITEM_DOCUMENT) if item.get_name().startswith("chap_")
    ]
    assert len(chap_items) == 2
    assert b"[PT] The tower stood tall" in chap_items[0].get_content()

    # Second run should reuse cached translations (only synopsis translated, 0 chapter scrapes)
    fake_http.get_calls.clear()
    tr_calls.clear()
    code2 = baixar.main([en_url, "--saida", str(out_dir)])
    assert code2 == 0
    assert fake_http.get_calls == [en_url]
    # Only synopsis was translated (not the 2 cached chapters)
    assert len(tr_calls) == 1

    # Running with --sem-traduzir should keep English and NOT call translator at all
    tr_calls.clear()
    out_en = tmp_path / "out_en"
    code3 = baixar.main([en_url, "--sem-traduzir", "--epub", "--saida", str(out_en)])
    assert code3 == 0
    assert len(tr_calls) == 0
    book_en = epub.read_epub(str(next((out_en / "Dark Tower").glob("*.epub"))))
    assert book_en.get_metadata("DC", "language")[0][0] == "en"


def test_audiobook_text_cleaning_voice_and_rate():
    assert resolve_voice("antonio") == "pt-BR-AntonioNeural"
    assert resolve_voice("FRANCISCA") == "pt-BR-FranciscaNeural"
    assert resolve_voice("en-US-GuyNeural") == "en-US-GuyNeural"

    assert normalize_rate("+15%") == "+15%"
    assert normalize_rate("1.2x") == "+20%"
    assert normalize_rate("0.9x") == "-10%"
    assert normalize_rate("-5%") == "-5%"

    html_body = (
        "<p>Primeiro parágrafo.</p>"
        "<p>***</p>"
        "<hr/>"
        "<table><tr><th>Nível</th><th>10</th></tr><tr><td>Vida</td><td>250</td></tr></table>"
        "<p>Final---do capítulo.</p>"
    )
    speech = html_to_speech_text(html_body, title="Capítulo 1")
    assert speech.startswith("Capítulo 1.")
    assert "***" not in speech
    assert "Nível: 10." in speech
    assert "Vida: 250." in speech
    assert "---" not in speech


def test_audiobook_volume_folders_id3_tags_resume_and_epub_import(tmp_path: Path):
    from mutagen.id3 import ID3

    novel = NovelInfo(
        url="https://exemplo.com/audio",
        title="Novel em Áudio",
        author="Autor Voz",
        language="pt",
    )
    chapters = [
        ChapterContent(
            index=i,
            title=f"Capítulo {i}",
            url=f"https://exemplo.com/cap-{i}",
            html_body=f"<p>Texto narrado do capítulo {i}.</p>",
        )
        for i in range(1, 6)
    ]

    # Minimal valid MP3 frame header + silence so mutagen ID3 reads cleanly
    fake_mp3_bytes = b"\xff\xfb\x90\x00" + (b"\x00" * 413)
    synth_calls: list[tuple[str, str, str]] = []

    async def fake_synth(text: str, voice: str, rate: str, dest: Path) -> None:
        synth_calls.append((text, voice, rate))
        dest.write_bytes(fake_mp3_bytes)

    img = Image.new("RGB", (300, 450), (20, 40, 80))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    cover_bytes = buf.getvalue()

    res = generate_audiobook_volumes(
        novel=novel,
        chapters=chapters,
        output_dir=tmp_path,
        chapters_per_volume=3,
        voice="antonio",
        rate="1.15x",
        cover_bytes=cover_bytes,
        concurrency=2,
        _synthesizer=fake_synth,
    )

    assert len(res.generated) == 5
    assert len(res.failed) == 0
    assert synth_calls[0][1] == "pt-BR-AntonioNeural"
    assert synth_calls[0][2] == "+15%"

    vol1_dir = tmp_path / "Novel em Áudio" / "Audiobook" / "Vol. 01 (Cap. 001-003)"
    vol2_dir = tmp_path / "Novel em Áudio" / "Audiobook" / "Vol. 02 (Cap. 004-005)"
    assert len(list(vol1_dir.glob("*.mp3"))) == 3
    assert len(list(vol2_dir.glob("*.mp3"))) == 2

    # Check ID3 metadata on first MP3
    tags = ID3(str(vol1_dir / "001 - Capítulo 1.mp3"))
    assert str(tags["TIT2"]) == "Capítulo 1"
    assert str(tags["TPE1"]) == "Autor Voz"
    assert str(tags["TALB"]) == "Novel em Áudio - Vol. 01"
    assert str(tags["TRCK"]) == "1/3"
    assert len(tags.getall("APIC")) == 1

    # Re-running without --forcar should skip all 5 existing MP3s
    synth_calls.clear()
    res2 = generate_audiobook_volumes(
        novel=novel,
        chapters=chapters,
        output_dir=tmp_path,
        chapters_per_volume=3,
        voice="antonio",
        _synthesizer=fake_synth,
    )
    assert len(res2.generated) == 0
    assert len(res2.skipped) == 5
    assert len(synth_calls) == 0

    # Test loading chapters back from a generated EPUB
    epubs = build_novel_volumes(
        novel=novel,
        chapters=chapters,
        output_dir=tmp_path / "epubs",
        chapters_per_volume=3,
        cover_bytes=cover_bytes,
    )
    loaded_novel, loaded_chs, loaded_cover = load_chapters_from_epub(epubs[0])
    assert loaded_novel.title == "Novel em Áudio"
    assert len(loaded_chs) == 3
    assert loaded_chs[0].index == 1
    assert loaded_cover is not None


def test_novelphoenix_adapter_orders_complete_links_by_url_number():
    url = "https://novelphoenix.com/novel/the-most-generous-master-ever"
    html = """
    <html>
      <head>
        <title>The Most Generous Master Ever - Novel Phoenix</title>
        <meta property="og:image" content="https://novelphoenix.com/covers/master.jpg" />
      </head>
      <body>
        <h1 class="novel-title">The Most Generous Master Ever</h1>
        <div class="author">Author: Heavenly Pen</div>
        <div class="summary"><p>A master who gives away priceless treasures.</p></div>
        <ul class="chapters">
          <li><a href="/novel/the-most-generous-master-ever/chapter-4">Chapter 4: Breakthrough</a></li>
          <li><a href="/novel/the-most-generous-master-ever/chapter-2">Chapter 2: Disciple</a></li>
          <li><a href="/novel/the-most-generous-master-ever/chapter-1">Chapter 1: System Awakens</a></li>
          <li><a href="/novel/the-most-generous-master-ever/chapter-3">Chapter 3: Gift</a></li>
          <li><a href="/novel/the-most-generous-master-ever/chapter-2">Chapter 2</a></li>
        </ul>
      </body>
    </html>
    """
    soup = make_soup(html)
    adapter = detect_adapter(url, soup)
    assert adapter.name == "novelphoenix"

    info = adapter.get_novel_info(url, soup, FakeHttp())
    assert info.title == "The Most Generous Master Ever"
    assert info.author == "Heavenly Pen"
    assert info.language == "en"
    assert info.cover_url == "https://novelphoenix.com/covers/master.jpg"
    assert [c.index for c in info.chapters] == [1, 2, 3, 4]
    assert [c.url for c in info.chapters] == [
        "https://novelphoenix.com/novel/the-most-generous-master-ever/chapter-1",
        "https://novelphoenix.com/novel/the-most-generous-master-ever/chapter-2",
        "https://novelphoenix.com/novel/the-most-generous-master-ever/chapter-3",
        "https://novelphoenix.com/novel/the-most-generous-master-ever/chapter-4",
    ]
    assert info.chapters[1].title == "Chapter 2: Disciple"


def test_novelphoenix_adapter_fills_missing_chapters_up_to_total():
    url = "https://www.novelphoenix.com/novel/cultivation-system-elder-edition"
    html = """
    <html>
      <body>
        <h1>Cultivation System: Elder Edition</h1>
        <div class="novel-meta">
          <span>1121 capítulos</span>
          <span>Status: Completed</span>
          <span>Último: <a href="/novel/cultivation-system-elder-edition/chapter-1121">Chapter 1121 Ending</a></span>
        </div>
        <div class="chapter-preview">
          <a href="/novel/cultivation-system-elder-edition/chapter-1">Chapter 1: Heart-Stitching Art</a>
          <a href="/novel/cultivation-system-elder-edition/chapter-2">Chapter 2: Second Step</a>
          <a href="/novel/cultivation-system-elder-edition/chapter-1121">Chapter 1121 Ending</a>
        </div>
      </body>
    </html>
    """
    soup = make_soup(html)
    adapter = detect_adapter(url, soup)
    assert adapter.name == "novelphoenix"

    info = adapter.get_novel_info(url, soup, FakeHttp())
    assert len(info.chapters) == 1121
    # No duplicates and exact 1..1121 sequential URLs
    assert len({c.url for c in info.chapters}) == 1121
    assert info.chapters[0].title == "Chapter 1: Heart-Stitching Art"
    assert info.chapters[0].url == "https://www.novelphoenix.com/novel/cultivation-system-elder-edition/chapter-1"
    assert info.chapters[2].title == "Chapter 3"
    assert info.chapters[2].url == "https://www.novelphoenix.com/novel/cultivation-system-elder-edition/chapter-3"
    assert info.chapters[-1].index == 1121
    assert info.chapters[-1].title == "Chapter 1121 Ending"
    assert info.chapters[-1].url == "https://www.novelphoenix.com/novel/cultivation-system-elder-edition/chapter-1121"


def test_novelphoenix_chapter_extraction_title_and_tip_removal():
    ch_url = "https://novelphoenix.com/novel/light-fortress/chapter-1150"
    ch_html = """
    <html>
      <head>
        <title>Chapter 1150 - Light Fortress - Novel Phoenix</title>
      </head>
      <body>
        <nav><a href="/novel/light-fortress">Light Fortress</a></nav>
        <div class="chapter-content">
          <h2>Chapter 1150: Siege of Dawn</h2>
          <p>The fortress gates glowed with golden runes as the enemy army marched closer across the valley.</p>
          <p>Inside the command hall, the commander raised his blade and gave the final order to the defenders.</p>
          <p>Tip: You can use left, right keyboard keys to browse between chapters. Tap the middle of the screen to reveal Reading Options.</p>
        </div>
      </body>
    </html>
    """
    http = FakeHttp(get_map={ch_url: ch_html})
    adapter = detect_adapter(ch_url, make_soup(ch_html))
    assert adapter.name == "novelphoenix"

    ch = adapter.get_chapter(ChapterRef(index=1150, title="Chapter 1150", url=ch_url), http)
    assert ch.title == "Chapter 1150: Siege of Dawn"
    assert "golden runes" in ch.html_body
    assert "command hall" in ch.html_body
    assert "Tip: You can use left" not in ch.html_body
    assert "Reading Options" not in ch.html_body
    assert "Reading Options" not in html_to_speech_text(ch.html_body, title=ch.title)

    # Also test title derivation when body has no Chapter N: heading
    ch_html_no_heading = """
    <html>
      <head>
        <title>Chapter 1150 - Light Fortress - Novel Phoenix</title>
      </head>
      <body>
        <nav><a href="/novel/light-fortress">Light Fortress</a></nav>
        <div class="chapter-content">
          <p>First paragraph of the siege with enough characters to be recognized as the main text container cleanly.</p>
          <p>Second paragraph describing the shields locking together along the battlement wall under the grey sky.</p>
        </div>
      </body>
    </html>
    """
    ch2 = adapter.get_chapter(
        ChapterRef(index=1150, title="Chapter 1150", url=ch_url),
        FakeHttp(get_map={ch_url: ch_html_no_heading}),
    )
    assert ch2.title == "Chapter 1150"
    assert ch2.title.lower().count("chapter 1150") == 1


def test_detect_adapter_routing_preserves_existing_sites():
    empty_soup = make_soup("<html><body></body></html>")
    assert detect_adapter("https://novelphoenix.com/novel/foo", empty_soup).name == "novelphoenix"
    assert detect_adapter("https://www.novelphoenix.com/novel/foo", empty_soup).name == "novelphoenix"
    assert detect_adapter("https://www.royalroad.com/fiction/1/foo", empty_soup).name == "royalroad"
    assert detect_adapter("https://www.scribblehub.com/series/1/foo/", empty_soup).name == "scribblehub"
    assert detect_adapter("https://novelmania.com.br/novels/foo", empty_soup).name == "novelmania"
    assert detect_adapter("https://novelbin.me/novel-book/foo", empty_soup).name == "novelfull"
    assert detect_adapter("https://www.lightnovelworld.co/novel/foo", empty_soup).name == "lightnovelpub"
    assert detect_adapter("https://random-blog.example/story/foo", empty_soup).name == "generic"


def test_stable_url_cache_key_legacy_reuse_and_no_title_collision(tmp_path: Path):
    base = tmp_path / ".cache"

    # 1. Legacy cache saved under old host-title key with original + translated chapter
    url_a = "https://www.royalroad.com/fiction/117531/cultivation-system-elder-edition"
    legacy_cache = NovelCache("www.royalroad.com-Old Displayed Title", base_dir=base)
    legacy_cache.save_novel(
        NovelInfo(url=url_a, title="Old Displayed Title", language="en")
    )
    legacy_cache.save_chapter(
        ChapterContent(index=1, title="Ch 1", url=f"{url_a}/ch1", html_body="<p>Original EN</p>")
    )
    legacy_cache.save_chapter(
        ChapterContent(index=1, title="Cap 1", url=f"{url_a}/ch1", html_body="<p>Traduzido PT</p>"),
        variant="pt_google",
    )

    # Opening with new URL-based key (even without www and with query params, and a changed title)
    # must reuse the existing legacy folder and preserve both original and translated chapters
    url_a_variant = "https://royalroad.com/fiction/117531/cultivation-system-elder-edition/?ref=home#top"
    reused = NovelCache(cache_key_from_url(url_a_variant), base_dir=base, novel_url=url_a_variant)
    assert reused.root == legacy_cache.root
    assert reused.load_chapter(1).html_body == "<p>Original EN</p>"
    assert reused.load_chapter(1, variant="pt_google").html_body == "<p>Traduzido PT</p>"

    # 2. Same novel with a new URL-based cache reuses cache even if displayed title changes
    url_same = "https://novelphoenix.com/novel/reborn-mage"
    c1 = NovelCache(cache_key_from_url(url_same), base_dir=base, novel_url=url_same)
    c1.save_novel(NovelInfo(url=url_same, title="Reborn Mage", language="en"))
    c1.save_chapter(ChapterContent(index=1, title="Ch 1", url=f"{url_same}/chapter-1", html_body="<p>Hello</p>"))

    c2 = NovelCache(cache_key_from_url(url_same + "/"), base_dir=base, novel_url=url_same + "/")
    assert c2.root == c1.root
    assert c2.load_chapter(1).html_body == "<p>Hello</p>"

    # 3. Two different novels with the SAME title on the SAME host never collide
    url_n1 = "https://novelphoenix.com/novel/shadow-king-1"
    url_n2 = "https://novelphoenix.com/novel/shadow-king-2"
    cache_n1 = NovelCache(cache_key_from_url(url_n1), base_dir=base, novel_url=url_n1)
    cache_n1.save_novel(NovelInfo(url=url_n1, title="Shadow King", language="en"))
    cache_n1.save_chapter(ChapterContent(index=1, title="Ch 1", url=f"{url_n1}/chapter-1", html_body="<p>Novel 1</p>"))

    cache_n2 = NovelCache(cache_key_from_url(url_n2), base_dir=base, novel_url=url_n2)
    cache_n2.save_novel(NovelInfo(url=url_n2, title="Shadow King", language="en"))
    cache_n2.save_chapter(ChapterContent(index=1, title="Ch 1", url=f"{url_n2}/chapter-1", html_body="<p>Novel 2</p>"))

    assert cache_n1.root != cache_n2.root
    assert cache_n1.load_chapter(1).html_body == "<p>Novel 1</p>"
    assert cache_n2.load_chapter(1).html_body == "<p>Novel 2</p>"


def test_html_builder_generates_semantic_volumes_with_toc_and_no_external_resources(tmp_path: Path):
    novel = NovelInfo(
        url="https://exemplo.com/novel/leitor-teste",
        title="Crônicas do Leitor",
        author="Autor Teste",
        language="pt",
    )
    chapters = [
        ChapterContent(
            index=i,
            title=f"Capítulo {i} - Título {i}",
            url=f"https://exemplo.com/cap-{i}",
            html_body=(
                f"<p>Texto principal do <em>capítulo {i}</em> com <strong>ênfase</strong>.</p>\n"
                f"<blockquote><p>Citação do capítulo {i}.</p></blockquote>\n"
                f"<table><tr><th>Atributo</th><th>Valor</th></tr><tr><td>Nível</td><td>{i}</td></tr></table>"
            ),
        )
        for i in range(1, 6)
    ]

    html_paths = build_novel_html_volumes(
        novel=novel,
        chapters=chapters,
        output_dir=tmp_path,
        chapters_per_volume=3,
    )

    assert len(html_paths) == 2
    assert html_paths[0].parent == tmp_path / "Crônicas do Leitor" / "Leitor"
    assert html_paths[0].name == "Vol. 01 (Cap. 001-003).html"
    assert html_paths[1].name == "Vol. 02 (Cap. 004-005).html"

    raw_vol1 = html_paths[0].read_text(encoding="utf-8")
    soup = BeautifulSoup(raw_vol1, "lxml")

    # Semantic lang & self-contained CSS
    assert soup.find("html")["lang"] == "pt-BR"
    style_text = soup.find("style").string or ""
    assert "max-width: 720px" in style_text
    assert "prefers-color-scheme" in style_text

    # Zero external resources (no external links, scripts, images, or http URLs)
    assert soup.find_all("link") == []
    assert soup.find_all("img") == []
    for sc in soup.find_all("script"):
        assert not sc.has_attr("src")
    assert "http://" not in raw_vol1
    assert "https://" not in raw_vol1

    # Closed <details> TOC at top with ordered anchor links
    details = soup.find("details")
    assert details is not None
    assert not details.has_attr("open")
    toc_links = [a["href"] for a in details.select("a[href]")]
    assert toc_links == ["#cap-1", "#cap-2", "#cap-3"]

    # Static articles in exact order, preserving formatting and without mid-story buttons
    main = soup.find("main")
    assert main is not None
    assert main.find_all("button") == []
    articles = main.find_all("article", recursive=False)
    assert [a["id"] for a in articles] == ["cap-1", "cap-2", "cap-3"]
    assert [a.find("h2").get_text(strip=True) for a in articles] == [
        "Capítulo 1 - Título 1",
        "Capítulo 2 - Título 2",
        "Capítulo 3 - Título 3",
    ]
    assert "<em>capítulo 1</em>" in str(articles[0])
    assert "<strong>ênfase</strong>" in str(articles[0])
    assert "<blockquote><p>Citação do capítulo 1.</p></blockquote>" in str(articles[0])
    assert "<table>" in str(articles[0])


def test_leitor_cli_from_epub_and_baixar_html_flags(tmp_path: Path, monkeypatch):
    # 1. Generate HTML directly from an existing EPUB via leitor.main (zero network)
    novel = NovelInfo(
        url="https://exemplo.com/novel/de-epub",
        title="Novel do EPUB",
        author="Escritor",
        language="pt",
    )
    chapters = [
        ChapterContent(
            index=i,
            title=f"Capítulo {i}",
            url=f"https://exemplo.com/cap-{i}",
            html_body=f"<p>Conteúdo estático do capítulo {i}.</p>",
        )
        for i in range(1, 4)
    ]
    epubs = build_novel_volumes(novel, chapters, output_dir=tmp_path / "epubs", chapters_per_volume=10)
    html_out = tmp_path / "html_from_epub"
    code = leitor.main([str(epubs[0]), "--por-volume", "2", "--saida", str(html_out)])
    assert code == 0

    exported = sorted((html_out / "Novel do EPUB" / "Leitor").glob("*.html"))
    assert [p.name for p in exported] == [
        "Vol. 01 (Cap. 001-002).html",
        "Vol. 02 (Cap. 003-003).html",
    ]
    assert "Conteúdo estático do capítulo 1." in exported[0].read_text(encoding="utf-8")

    # 2. baixar.main with --html and --apenas-html
    novel_url = "https://exemplo.com/novel/combo"
    novel_html = """
    <html lang="pt-BR">
      <body>
        <div class="post-title"><h1>Combo Novel</h1></div>
        <div class="author-content"><a href="#">Autor</a></div>
        <div class="summary__content"><p>Sinopse.</p></div>
        <ul>
          <li class="wp-manga-chapter"><a href="/cap-1">Capítulo 1</a></li>
          <li class="wp-manga-chapter"><a href="/cap-2">Capítulo 2</a></li>
        </ul>
      </body>
    </html>
    """
    pages = {
        novel_url: novel_html,
        "https://exemplo.com/cap-1": (
            '<html><body><h1>Capítulo 1</h1><div class="reading-content">'
            "<p>Primeiro capítulo completo com texto longo o suficiente para passar na extração de conteúdo do adaptador.</p>"
            "</div></body></html>"
        ),
        "https://exemplo.com/cap-2": (
            '<html><body><h1>Capítulo 2</h1><div class="reading-content">'
            "<p>Segundo capítulo completo com texto longo o suficiente para passar na extração de conteúdo do adaptador.</p>"
            "</div></body></html>"
        ),
    }
    fake_http = FakeHttp(get_map=pages)
    monkeypatch.setattr(baixar, "HttpClient", lambda delay=0.5: fake_http)
    monkeypatch.setattr(
        baixar,
        "NovelCache",
        lambda key, novel_url=None: NovelCache(key, base_dir=tmp_path / ".cache", novel_url=novel_url),
    )

    # Default baixar.main generates HTML first (no EPUB unless --epub is passed)
    out_default = tmp_path / "out_default"
    assert baixar.main([novel_url, "--saida", str(out_default)]) == 0
    assert len(list((out_default / "Combo Novel").glob("*.epub"))) == 0
    assert len(list((out_default / "Combo Novel" / "Leitor").glob("*.html"))) == 1

    # With --epub, generates both HTML and EPUB
    out_both = tmp_path / "out_both"
    assert baixar.main([novel_url, "--epub", "--saida", str(out_both)]) == 0
    assert len(list((out_both / "Combo Novel").glob("*.epub"))) == 1
    assert len(list((out_both / "Combo Novel" / "Leitor").glob("*.html"))) == 1

    # With --apenas-epub, generates only EPUB
    out_only_epub = tmp_path / "out_only_epub"
    assert baixar.main([novel_url, "--apenas-epub", "--saida", str(out_only_epub)]) == 0
    assert len(list((out_only_epub / "Combo Novel").glob("*.epub"))) == 1
    assert len(list((out_only_epub / "Combo Novel" / "Leitor").glob("*.html"))) == 0


def test_novelphoenix_ui_junk_stripped_on_scrape_and_cached_export_plus_html_edit_to_epub(tmp_path: Path):
    # 1. Verify cached PT-BR chapter with Novel Phoenix footer/header junk gets stripped on HTML & EPUB export
    novel = NovelInfo(
        url="https://novelphoenix.com/novel/the-most-generous-master-ever",
        title="The Most Generous Master Ever",
        author="Author",
        language="pt",
    )
    dirty_cached_ch = ChapterContent(
        index=1,
        title="Capítulo 1 - Um General Sem Exército",
        url="https://novelphoenix.com/novel/the-most-generous-master-ever/chapter-1",
        html_body=(
            "<p>Restaurar posição de rolagem</p>\n"
            "<h3>Capítulo 1: Um General Sem Exército</h3>\n"
            "<p>Leste da Grande Desolação. Seita Reparação do Céu.</p>\n"
            "<p>Compartilhe com seus amigos</p>\n"
            "<p>Se você encontrar algum erro (conteúdo fora do padrão, redirecionamento de anúncios, links quebrados, etc.), informe-nos para que possamos corrigi-lo o mais rápido possível.</p>\n"
            "<p>Relatório</p>"
        ),
    )

    html_paths = build_novel_html_volumes(novel, [dirty_cached_ch], output_dir=tmp_path, chapters_per_volume=100)
    html_text = html_paths[0].read_text(encoding="utf-8")
    assert "Leste da Grande Desolação." in html_text
    assert "Restaurar posição de rolagem" not in html_text
    assert "Compartilhe com seus amigos" not in html_text
    assert "Se você encontrar algum erro" not in html_text
    assert "<p>Relatório</p>" not in html_text
    assert "<h3>Capítulo 1: Um General Sem Exército</h3>" not in html_text

    # 2. Simulate user editing the HTML manually and converting it to EPUB via gerar_epub.main
    edited_text = html_text.replace("Seita Reparação do Céu.", "Seita da Restauração Celestial.")
    html_paths[0].write_text(edited_text, encoding="utf-8")

    code = gerar_epub.main([str(html_paths[0]), "--saida", str(tmp_path)])
    assert code == 0

    epubs = list((tmp_path / "The Most Generous Master Ever").glob("*.epub"))
    assert len(epubs) == 1
    book = epub.read_epub(str(epubs[0]))
    chap_doc = next(i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.get_name().startswith("chap_"))
    content_str = chap_doc.get_content().decode("utf-8")
    assert "Seita da Restauração Celestial." in content_str
    assert "Compartilhe com seus amigos" not in content_str
    assert "Relatório" not in content_str


def test_adaptive_delay_backoff_retry_after_recovery_and_cli_forwarding(tmp_path: Path, monkeypatch):
    # Default --delay stays 0.5s
    assert baixar.parse_args([]).delay == 0.5

    # create_translator honors passed delay for both engines
    assert create_translator("google", delay=1.25).delay == 1.25
    assert create_translator("gemini", gemini_api_key="k", delay=0.25).delay == 0.25

    # AdaptivePacer: doubles up to 30s cap, respects Retry-After, and recovers after successes
    pacer = AdaptivePacer(base_delay=0.5, max_delay=30.0, recovery_streak=3)
    assert pacer.on_rate_limit() == 1.0
    assert pacer.on_rate_limit() == 2.0
    assert pacer.on_rate_limit(retry_after="7") == 7.0
    assert pacer.on_rate_limit() == 14.0
    assert pacer.on_rate_limit() == 28.0
    assert pacer.on_rate_limit() == 30.0  # capped at 30s

    # Recovers gradually after consecutive successes back to base_delay
    for _ in range(40):
        pacer.on_success()
    assert pacer.current_delay == 0.5

    # HttpClient backs off on 429 (with Retry-After) & 403 rate-limit, then recovers on 200s
    class Resp:
        def __init__(self, status_code: int, text: str = "", headers: dict | None = None):
            self.status_code = status_code
            self.text = text
            self.headers = headers or {}
            self.content = text.encode("utf-8")

    responses = [
        Resp(429, "Too many requests", {"Retry-After": "4"}),
        Resp(403, "Rate limit exceeded"),
        Resp(200, "<html>ok</html>"),
        Resp(200, "<html>ok</html>"),
        Resp(200, "<html>ok</html>"),
        Resp(200, "<html>ok</html>"),
    ]
    sleeps: list[float] = []

    class FakeHttpSession:
        def request(self, **kwargs):
            return responses.pop(0)

        def close(self):
            pass

    client = HttpClient(delay=0.5, max_retries=4, _session=FakeHttpSession(), _sleep_fn=sleeps.append)
    assert client.get("https://exemplo.com/cap-1") == "<html>ok</html>"
    assert 4.0 in sleeps
    assert 8.0 in sleeps  # doubled from 4.0 on the 403
    # First 200 after a high spike (> 4s) already starts fast recovery (8.0 -> 4.0)
    assert client.current_delay == 4.0
    # More successes continue stepping delay down toward base_delay
    client.get("https://exemplo.com/cap-2")
    client.get("https://exemplo.com/cap-3")
    client.get("https://exemplo.com/cap-4")
    assert client.current_delay < 4.0

    # GoogleWebTranslator uses adaptive backoff on 429 with Retry-After
    tr_sleeps: list[float] = []

    class TrResp:
        def __init__(self, status_code: int, payload=None, headers: dict | None = None):
            self.status_code = status_code
            self._payload = payload
            self.headers = headers or {}
            self.text = str(payload or "")

        def json(self):
            return self._payload

    tr_queue = [
        TrResp(429, "limit", {"Retry-After": "6"}),  # clients5 429
        TrResp(429, "limit", {"Retry-After": "6"}),  # gtx fallback 429
        TrResp(200, ["Olá"]),                        # retry succeeds
    ]

    class FakeTrSession:
        headers = {}

        def post(self, *args, **kwargs):
            return tr_queue.pop(0)

    tr = GoogleWebTranslator(delay=0.5, max_retries=3, _session=FakeTrSession(), _sleep_fn=tr_sleeps.append)
    assert tr.translate_text("Hello") == "Olá"
    assert 6.0 in tr_sleeps
    assert tr.current_delay == 3.0  # fast recovery from 6.0 spike after success

    # CLI forwards --delay to create_translator
    seen_delay: list[float] = []
    en_url = "https://www.royalroad.com/fiction/777/speed-test"
    pages = {
        en_url: (
            '<html lang="en"><head><script>window.chapters=[{"title":"Chapter 1","url":"/fiction/777/speed-test/chapter/1/c1"}];</script></head>'
            '<body><div class="fic-title"><h1>Speed Test</h1><h4><a href="/u/1">Auth</a></h4></div></body></html>'
        ),
        "https://www.royalroad.com/fiction/777/speed-test/chapter/1/c1": (
            '<html><body><div class="fic-header"><h1>Chapter 1</h1></div>'
            '<div class="chapter-inner chapter-content"><p>A bright morning arrived over the valley.</p></div></body></html>'
        ),
    }
    monkeypatch.setattr(baixar, "HttpClient", lambda delay=0.5: FakeHttp(get_map=pages))
    monkeypatch.setattr(
        baixar,
        "NovelCache",
        lambda key, novel_url=None: NovelCache(key, base_dir=tmp_path / ".cache", novel_url=novel_url),
    )

    def capture_translator(**kwargs):
        seen_delay.append(kwargs["delay"])
        return GoogleWebTranslator(delay=0, _backend=lambda t: f"PT:{t}")

    monkeypatch.setattr(baixar, "create_translator", capture_translator)
    assert baixar.main([en_url, "--delay", "1.75", "--saida", str(tmp_path / "out")]) == 0
    assert seen_delay == [1.75]


def test_cleaner_removes_anti_copy_amazon_kindle_notices_but_keeps_narrative():
    raw = """
    <div id="chapter-content">
      <p>If you are reading this on Amazon, it was stolen. Please report the seller immediately.</p>
      <p>Please report this book if you find it on Kindle or any other paid site.</p>
      <p>Se você está lendo este livro na Amazon ou no Kindle, ele foi roubado. Por favor, denuncie!</p>
      <p>Por favor, denuncie este livro se o encontrar à venda na Amazon ou em outro site pago.</p>
      <p>“We need to send a report about the Amazon expedition before dawn,” Captain Lin said.</p>
      <p>He filed his report after crossing the Amazon river and rested by the campfire.</p>
      <p>— O relatório sobre a Amazônia chegou hoje cedo — disse o capitão.</p>
    </div>
    """
    soup = BeautifulSoup(raw, "lxml")
    cleaned = clean_chapter_html(soup.select_one("#chapter-content"))

    # Anti-copy notices stripped
    assert "stolen" not in cleaned
    assert "Kindle" not in cleaned
    assert "foi roubado" not in cleaned
    assert "denuncie este livro" not in cleaned

    # Legitimate narrative & dialogue preserved
    assert "Amazon expedition before dawn" in cleaned
    assert "crossing the Amazon river" in cleaned
    assert "relatório sobre a Amazônia" in cleaned


def test_novelphoenix_total_does_not_inflate_from_recommendations_or_synopsis():
    # Case 1: No reliable total in novel info; synopsis/related/comments have big numbers -> stay at max linked (3)
    url = "https://novelphoenix.com/novel/quiet-village"
    html_no_meta_total = """
    <html>
      <body>
        <h1>Quiet Village</h1>
        <div class="synopsis">
          <p>Inspired by 900 chapters of ancient chronicles and legends.</p>
        </div>
        <div class="chapters">
          <a href="/novel/quiet-village/chapter-1">Chapter 1: Dawn</a>
          <a href="/novel/quiet-village/chapter-2">Chapter 2: Noon</a>
          <a href="/novel/quiet-village/chapter-3">Chapter 3: Dusk</a>
        </div>
        <aside class="recommended-novels">
          <div>Other Epic Novel - 2500 chapters - Latest: Chapter 2500</div>
        </aside>
        <div class="comments">
          <p>I already read 4000 chapters of another story!</p>
        </div>
      </body>
    </html>
    """
    soup1 = make_soup(html_no_meta_total)
    adapter = detect_adapter(url, soup1)
    info1 = adapter.get_novel_info(url, soup1, FakeHttp())
    assert len(info1.chapters) == 3
    assert [c.index for c in info1.chapters] == [1, 2, 3]

    # Case 2: Reliable total (12 chapters) inside .novel-meta + bigger number (3000 chapters) in related sidebar -> 12
    html_with_meta = """
    <html>
      <body>
        <div class="novel-header">
          <h1>Quiet Village</h1>
          <div class="novel-meta">
            <span>Status: Ongoing</span>
            <span>12 chapters</span>
          </div>
          <div class="synopsis"><p>Over 500 chapters of lore.</p></div>
        </div>
        <div class="chapters">
          <a href="/novel/quiet-village/chapter-1">Chapter 1: Dawn</a>
          <a href="/novel/quiet-village/chapter-2">Chapter 2: Noon</a>
        </div>
        <div class="related-novels">
          <span>Mega Cultivation - 3000 chapters</span>
        </div>
      </body>
    </html>
    """
    soup2 = make_soup(html_with_meta)
    info2 = adapter.get_novel_info(url, soup2, FakeHttp())
    assert len(info2.chapters) == 12
    assert info2.chapters[-1].url == "https://novelphoenix.com/novel/quiet-village/chapter-12"


def test_instalar_bat_fallback_and_python_version_check(tmp_path: Path):
    import os
    import subprocess
    import sys

    bat_path = Path(__file__).resolve().parent.parent / "instalar.bat"
    bat_text = bat_path.read_text(encoding="utf-8")

    # Must not use %errorlevel% inside parenthesized blocks and must enforce Python 3.10+
    assert "%errorlevel%" not in bat_text.lower()
    assert "(3, 10)" in bat_text
    assert "goto try_python" in bat_text.lower()

    # On Windows, simulate py.bat failing and python.bat reporting Python 3.9 -> fallback must trigger and reject 3.9
    if sys.platform == "win32":
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir()
        (fake_bin / "py.bat").write_text("@echo off\r\nexit /b 1\r\n", encoding="ascii")
        (fake_bin / "python.bat").write_text(
            "@echo off\r\nif \"%1\"==\"--version\" (\r\n  echo Python 3.9.13\r\n  exit /b 0\r\n)\r\nexit /b 1\r\n",
            encoding="ascii",
        )
        # Copy instalar.bat into tmp_path so cd /d "%~dp0" stays isolated
        test_bat = tmp_path / "instalar.bat"
        test_bat.write_text(bat_text.replace("pause", "rem pause"), encoding="utf-8")

        env = dict(os.environ)
        env["PATH"] = f"{fake_bin};{os.environ.get('SystemRoot', r'C:\\Windows')}\\System32"
        proc = subprocess.run(
            ["cmd.exe", "/c", str(test_bat)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 1
        assert "Python 3.9.13" in proc.stdout
        assert "3.10" in proc.stdout


def test_parallel_baixar_preserves_chapter_order_in_html(tmp_path: Path, monkeypatch):
    novel_url = "https://exemplo.com/novel/parallel-order"
    links_html = "\n".join(
        f'<li class="wp-manga-chapter"><a href="/cap-{i}">Capítulo {i}</a></li>'
        for i in range(1, 9)
    )
    pages = {
        novel_url: (
            f'<html lang="pt-BR"><body><div class="post-title"><h1>Parallel Order</h1></div>'
            f'<div class="author-content"><a href="#">Autor</a></div>'
            f'<div class="summary__content"><p>Sinopse.</p></div><ul>{links_html}</ul></body></html>'
        )
    }
    for i in range(1, 9):
        pages[f"https://exemplo.com/cap-{i}"] = (
            f'<html><body><h1>Capítulo {i}</h1><div class="reading-content">'
            f"<p>Conteúdo longo do capítulo número {i} garantindo que a ordenação paralela permaneça exatamente correta.</p>"
            f"</div></body></html>"
        )

    monkeypatch.setattr(baixar, "HttpClient", lambda delay=0.5: FakeHttp(get_map=pages))
    monkeypatch.setattr(
        baixar,
        "NovelCache",
        lambda key, novel_url=None: NovelCache(key, base_dir=tmp_path / ".cache", novel_url=novel_url),
    )

    out_dir = tmp_path / "out_parallel"
    assert baixar.main([novel_url, "--paralelo", "4", "--saida", str(out_dir)]) == 0

    html_file = out_dir / "Parallel Order" / "Leitor" / "Vol. 01 (Cap. 001-008).html"
    soup = BeautifulSoup(html_file.read_text(encoding="utf-8"), "lxml")
    article_ids = [a["id"] for a in soup.select("main > article")]
    assert article_ids == [f"cap-{i}" for i in range(1, 9)]


def test_cloudflare_429_retries_with_backoff_instead_of_aborting():
    class Resp:
        def __init__(self, status_code: int, text: str, headers: dict | None = None):
            self.status_code = status_code
            self.text = text
            self.headers = headers or {}
            self.content = text.encode("utf-8")

    # 429 served with Cloudflare wording must retry with adaptive backoff (NOT raise BlockedError)
    queue = [
        Resp(429, "<html><title>Just a moment...</title>Too many requests</html>", {"Retry-After": "3"}),
        Resp(200, "<html><body>Chapter OK</body></html>"),
    ]
    sleeps: list[float] = []

    class FakeSess:
        def request(self, **kwargs):
            return queue.pop(0)

        def close(self):
            pass

    client = HttpClient(delay=0.5, _session=FakeSess(), _sleep_fn=sleeps.append)
    assert client.get("https://novelfull.net/ch-155") == "<html><body>Chapter OK</body></html>"
    assert 3.0 in sleeps

    # Real 403 Cloudflare CAPTCHA/Turnstile still raises BlockedError immediately
    queue_403 = [Resp(403, "<html><title>Just a moment...</title>challenges.cloudflare.com</html>")]

    class FakeSess403:
        def request(self, **kwargs):
            return queue_403.pop(0)

        def close(self):
            pass

    client403 = HttpClient(delay=0.5, _session=FakeSess403(), _sleep_fn=lambda _: None)
    try:
        client403.get("https://novelfull.net/blocked")
        assert False, "Expected BlockedError on HTTP 403 Cloudflare challenge"
    except BlockedError:
        pass


def test_updater_discovers_cached_and_output_novels_and_checks_saved_url(tmp_path: Path):
    cache_base = tmp_path / ".cache"
    out_base = tmp_path / "output"

    # 1. Cached novel with saved URL and 2 chapters downloaded locally
    url = "https://novelphoenix.com/novel/star-blade"
    c = NovelCache(cache_key_from_url(url), base_dir=cache_base, novel_url=url)
    c.save_novel(NovelInfo(url=url, title="Star Blade", author="Auth", language="en", source="novelphoenix"))
    c.save_chapter(ChapterContent(index=1, title="Ch 1", url=f"{url}/chapter-1", html_body="<p>One</p>"))
    c.save_chapter(ChapterContent(index=2, title="Ch 2", url=f"{url}/chapter-2", html_body="<p>Two</p>"))

    # 2. Output-only novel without cache / without URL
    orphan_dir = out_base / "Lost Chronicle" / "Leitor"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "Vol. 01 (Cap. 001-050).html").write_text("<html></html>", encoding="utf-8")

    tracked = discover_tracked_novels(cache_dir=cache_base, output_dir=out_base, library_file=tmp_path / "none.json")
    by_title = {n.title: n for n in tracked}
    assert "Star Blade" in by_title
    assert by_title["Star Blade"].url == url
    assert by_title["Star Blade"].last_local_index == 2
    assert "Lost Chronicle" in by_title
    assert by_title["Lost Chronicle"].url == ""
    assert by_title["Lost Chronicle"].last_local_index == 50

    # Check saved URL with 4 chapters remotely -> +2 updates
    remote_html_4 = """
    <html><body>
      <div class="novel-header"><h1>Star Blade</h1><div class="novel-meta"><span>4 chapters</span></div></div>
      <a href="/novel/star-blade/chapter-1">Chapter 1</a>
      <a href="/novel/star-blade/chapter-4">Chapter 4</a>
    </body></html>
    """
    res_up = check_novel_update(by_title["Star Blade"], FakeHttp(get_map={url: remote_html_4}))
    assert res_up.status == "has_updates"
    assert res_up.remote_chapters == 4
    assert res_up.new_chapters == 2
    assert res_up.found_via_search is False

    # Check saved URL with 2 chapters remotely -> up to date
    remote_html_2 = """
    <html><body>
      <div class="novel-header"><h1>Star Blade</h1><div class="novel-meta"><span>2 chapters</span></div></div>
      <a href="/novel/star-blade/chapter-1">Chapter 1</a>
      <a href="/novel/star-blade/chapter-2">Chapter 2</a>
    </body></html>
    """
    res_ok = check_novel_update(by_title["Star Blade"], FakeHttp(get_map={url: remote_html_2}))
    assert res_ok.status == "up_to_date"
    assert res_ok.new_chapters == 0

    # Volume boundary alignment for incremental updates
    assert volume_start_for_update(0, 100) == 1
    assert volume_start_for_update(50, 100) == 1
    assert volume_start_for_update(100, 100) == 101
    assert volume_start_for_update(151, 100) == 101


def test_updater_fallback_searches_supported_sites_when_url_missing_or_unavailable():
    class MissingAwareHttp(FakeHttp):
        def get(self, url: str, headers=None, params=None) -> str:
            if url in self.get_map:
                return self.get_map[url]
            raise FetchError(f"HTTP 404 ao acessar {url}")

    # Case A: Novel has NO saved URL -> finds via NovelPhoenix slug probe
    phoenix_url = "https://novelphoenix.com/novel/lost-chronicle"
    phoenix_html = """
    <html><body>
      <div class="novel-header">
        <h1>Lost Chronicle</h1>
        <div class="novel-meta"><span>120 chapters</span></div>
      </div>
      <a href="/novel/lost-chronicle/chapter-1">Chapter 1</a>
    </body></html>
    """
    http_a = MissingAwareHttp(get_map={phoenix_url: phoenix_html})
    orphan = TrackedNovel(title="Lost Chronicle", url="", local_chapters=50, last_local_index=50)
    res_a = check_novel_update(orphan, http_a)
    assert res_a.status == "has_updates"
    assert res_a.found_via_search is True
    assert res_a.resolved_url == phoenix_url
    assert res_a.resolved_source == "novelphoenix"
    assert res_a.remote_chapters == 120
    assert res_a.new_chapters == 70

    # Case B: Saved URL fails (404) -> falls back to NovelFull search and finds 15 chapters
    dead_url = "https://deadsite.example/novel/iron-mage"
    nf_search = "https://novelfull.net/search?keyword=Iron+Mage"
    nf_novel = "https://novelfull.net/iron-mage.html"
    nf_ajax = "https://novelfull.net/ajax/chapter-archive?novelId=iron-mage"
    nf_chapters = "".join(
        f'<li><a href="/iron-mage/chapter-{i}.html">Chapter {i}</a></li>' for i in range(1, 16)
    )
    http_b = MissingAwareHttp(
        get_map={
            nf_search: f'<html><body><div class="list-novel"><h3 class="novel-title"><a href="{nf_novel}">Iron Mage</a></h3></div></body></html>',
            nf_novel: '<html><body><h3 class="title">Iron Mage</h3><div id="rating" data-novel-id="iron-mage"></div><div class="books"><div class="book"></div></div></body></html>',
            nf_ajax: f'<ul class="list-chapter">{nf_chapters}</ul>',
        }
    )
    broken = TrackedNovel(title="Iron Mage", url=dead_url, local_chapters=10, last_local_index=10)
    res_b = check_novel_update(broken, http_b)
    assert res_b.status == "has_updates"
    assert res_b.found_via_search is True
    assert res_b.resolved_url == nf_novel
    assert res_b.resolved_source == "novelfull"
    assert res_b.remote_chapters == 15
    assert res_b.new_chapters == 5


def test_atualizar_cli_check_and_auto_download_offline(tmp_path: Path, monkeypatch):
    cache_base = tmp_path / ".cache"
    out_base = tmp_path / "output"
    url = "https://novelphoenix.com/novel/jade-path"

    c = NovelCache(cache_key_from_url(url), base_dir=cache_base, novel_url=url)
    c.save_novel(NovelInfo(url=url, title="Jade Path", author="Auth", language="en", source="novelphoenix"))
    c.save_chapter(ChapterContent(index=102, title="Ch 102", url=f"{url}/chapter-102", html_body="<p>Old</p>"))

    remote_html = """
    <html><body>
      <div class="novel-header"><h1>Jade Path</h1><div class="novel-meta"><span>110 chapters</span></div></div>
      <a href="/novel/jade-path/chapter-1">Chapter 1</a>
    </body></html>
    """
    monkeypatch.setattr(atualizar, "HttpClient", lambda delay=0.5: FakeHttp(get_map={url: remote_html}))

    # 1. --apenas-checar exits 0 without invoking baixar.main
    launched: list[list[str]] = []
    monkeypatch.setattr(atualizar.baixar, "main", lambda argv: (launched.append(argv) or 0))

    rc1 = atualizar.main(
        ["--apenas-checar", "--cache-dir", str(cache_base), "--saida", str(out_base), "--biblioteca", str(tmp_path / "b.json")]
    )
    assert rc1 == 0
    assert launched == []

    # 2. --baixar triggers baixar.main starting at volume boundary 101 (so Vol. 02 stays complete)
    rc2 = atualizar.main(
        ["--baixar", "--cache-dir", str(cache_base), "--saida", str(out_base), "--biblioteca", str(tmp_path / "b.json")]
    )
    assert rc2 == 0
    assert len(launched) == 1
    assert launched[0][0] == url
    assert "--inicio" in launched[0]
    assert launched[0][launched[0].index("--inicio") + 1] == "101"









