from __future__ import annotations

import io
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub
from PIL import Image

import baixar
from scraper.adapters import detect_adapter
from scraper.adapters.base import make_soup
from scraper.audiobook import (
    generate_audiobook_volumes,
    html_to_speech_text,
    load_chapters_from_epub,
    normalize_rate,
    resolve_voice,
)
from scraper.cache import NovelCache
from scraper.cleaner import clean_chapter_html
from scraper.epub_builder import build_novel_volumes
from scraper.models import ChapterContent, ChapterRef, NovelInfo
from scraper.translator import GeminiTranslator, GoogleWebTranslator, TranslationError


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
    monkeypatch.setattr(baixar, "NovelCache", lambda key: NovelCache(key, base_dir=tmp_path / ".cache"))

    out_dir = tmp_path / "out"
    code = baixar.main([novel_url, "--por-volume", "2", "--saida", str(out_dir)])
    assert code == 0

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
        def post(self, url, json=None, timeout=None):
            assert "gemini-2.5-flash:generateContent" in url
            return FakeResp()

    tr = GeminiTranslator(api_key="test-key", delay=0, _session=FakeSession())
    result = tr.translate_html("<p>He opened the <em>door</em> silently.</p>")
    assert result == "<p>Ele abriu a <em>porta</em> silenciosamente.</p>"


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
    monkeypatch.setattr(baixar, "NovelCache", lambda key: NovelCache(key, base_dir=tmp_path / ".cache"))
    monkeypatch.setattr(
        baixar,
        "create_translator",
        lambda **kwargs: GoogleWebTranslator(delay=0, _backend=fake_tr),
    )

    out_dir = tmp_path / "out_tr"
    code = baixar.main([en_url, "--saida", str(out_dir)])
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
    code3 = baixar.main([en_url, "--sem-traduzir", "--saida", str(out_en)])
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


