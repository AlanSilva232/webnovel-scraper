from __future__ import annotations

import argparse
import math
import sys
from dataclasses import replace
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import audiobook as audiobook_cli
from scraper.epub_builder import build_novel_volumes
from scraper.html_builder import load_chapters_from_html
from scraper.models import ChapterContent, NovelInfo, safe_filename

console = Console()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="gerar_epub.py",
        description=(
            "Gera arquivos EPUB por volume a partir dos arquivos HTML do Leitor (incluindo suas edições manuais) "
            "ou diretamente a partir do cache."
        ),
    )
    parser.add_argument(
        "origem",
        nargs="?",
        help="Caminho de um arquivo .html, pasta Leitor com vários .html, ou deixe vazio para detectar automaticamente.",
    )
    parser.add_argument(
        "-v",
        "--por-volume",
        type=int,
        default=100,
        help="Quantidade de capítulos por volume EPUB (padrão: 100).",
    )
    parser.add_argument(
        "-o",
        "--saida",
        default="output",
        help="Pasta base de saída dos EPUBs (padrão: output).",
    )
    parser.add_argument(
        "--original",
        action="store_true",
        help="Se gerar direto do .cache, usa capítulos no idioma original.",
    )
    return parser.parse_args(argv)


def _find_cached_cover_and_desc(novel_title: str, cache_base: Path = Path(".cache")) -> tuple[bytes | None, str]:
    if not cache_base.exists():
        return None, ""
    target = safe_filename(novel_title).lower()
    for folder in sorted(cache_base.iterdir()):
        if not folder.is_dir():
            continue
        novel_file = folder / "novel.json"
        if not novel_file.exists():
            continue
        try:
            import json

            data = json.loads(novel_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if safe_filename(str(data.get("title") or "")).lower() != target:
            continue
        cover_bytes: bytes | None = None
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            cand = folder / f"cover{ext}"
            if cand.exists():
                cover_bytes = cand.read_bytes()
                break
        return cover_bytes, str(data.get("description") or "")
    return None, ""


def _discover_html_dirs(output_base: Path = Path("output")) -> list[dict]:
    if not output_base.exists():
        return []
    found: list[dict] = []
    for novel_dir in sorted(output_base.iterdir()):
        leitor_dir = novel_dir / "Leitor"
        if not leitor_dir.is_dir():
            continue
        html_files = sorted(leitor_dir.glob("*.html"))
        if html_files:
            found.append(
                {
                    "title": novel_dir.name,
                    "leitor_dir": leitor_dir,
                    "files": html_files,
                }
            )
    return found


def _load_from_html_files(html_files: list[Path]) -> tuple[NovelInfo, list[ChapterContent]]:
    merged_chapters: dict[int, ChapterContent] = {}
    base_novel: NovelInfo | None = None
    for path in sorted(html_files):
        novel, chs = load_chapters_from_html(path)
        if base_novel is None:
            base_novel = novel
        for ch in chs:
            merged_chapters[ch.index] = ch

    if base_novel is None:
        raise RuntimeError("Nenhum arquivo HTML válido encontrado.")

    ordered = [merged_chapters[idx] for idx in sorted(merged_chapters)]
    return base_novel, ordered


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.por_volume < 1:
        console.print("[bold red]Erro:[/] --por-volume deve ser pelo menos 1.")
        return 1

    output_root = Path(args.saida)
    origem = (args.origem or "").strip()

    novel: NovelInfo
    chapters: list[ChapterContent]
    cover_bytes: bytes | None = None
    source_desc = ""

    if origem:
        p = Path(origem)
        if not p.exists():
            console.print(f"[bold red]Erro:[/] caminho não encontrado: {p}")
            return 1
        if p.is_file():
            novel, chapters = _load_from_html_files([p])
            source_desc = p.name
        else:
            html_files = sorted(p.glob("*.html"))
            if not html_files and (p / "Leitor").is_dir():
                html_files = sorted((p / "Leitor").glob("*.html"))
            if not html_files:
                console.print(f"[bold red]Erro:[/] nenhum arquivo .html encontrado em {p}")
                return 1
            novel, chapters = _load_from_html_files(html_files)
            source_desc = f"{len(html_files)} arquivo(s) HTML"
        cover_bytes, cached_desc = _find_cached_cover_and_desc(novel.title)
        if cached_desc and not novel.description:
            novel = replace(novel, description=cached_desc)
    else:
        html_dirs = _discover_html_dirs(output_root)
        if html_dirs:
            if len(html_dirs) == 1:
                chosen = html_dirs[0]
            else:
                tbl = Table(title="Leitores HTML prontos para converter em EPUB")
                tbl.add_column("#", style="cyan")
                tbl.add_column("Novel")
                tbl.add_column("Volumes HTML")
                for idx, item in enumerate(html_dirs, start=1):
                    tbl.add_row(str(idx), item["title"], str(len(item["files"])))
                console.print(tbl)
                try:
                    pick = console.input("[bold cyan]Escolha o número (padrão 1):[/] ").strip() or "1"
                    chosen = html_dirs[int(pick) - 1]
                except (ValueError, IndexError, EOFError, KeyboardInterrupt):
                    console.print("[red]Seleção inválida.[/]")
                    return 1

            novel, chapters = _load_from_html_files(chosen["files"])
            source_desc = f"{len(chosen['files'])} arquivo(s) HTML de {chosen['leitor_dir']}"
            cover_bytes, cached_desc = _find_cached_cover_and_desc(novel.title)
            if cached_desc and not novel.description:
                novel = replace(novel, description=cached_desc)
        else:
            cached = audiobook_cli._discover_cached_novels()
            if not cached:
                console.print(
                    "[yellow]Nenhum HTML em output/ nem novel em .cache/ encontrado.[/]\n"
                    "Rode primeiro: [bold].\\baixar.bat <link>[/]"
                )
                return 1
            chosen = cached[0]
            novel, chapters, cover_bytes = audiobook_cli._load_from_cache_entry(
                chosen, use_original=args.original
            )
            if not args.original and chosen["tr_dir"] is not None and chosen["tr_count"] > 0:
                novel = replace(novel, language="pt")
            source_desc = f"cache ({chosen['title']})"

    if not chapters:
        console.print("[bold red]Nenhum capítulo disponível para gerar EPUB.[/]")
        return 1

    target_dir = (output_root / safe_filename(novel.title, max_len=90)).resolve()
    info = Table(show_header=False, box=None, padding=(0, 1))
    info.add_row("[bold]Novel:[/]", novel.title)
    info.add_row("[bold]Origem:[/]", source_desc)
    info.add_row("[bold]Capítulos:[/]", f"{len(chapters)} ({chapters[0].index}–{chapters[-1].index})")
    info.add_row("[bold]Capa:[/]", "Sim (do cache)" if cover_bytes else "Não encontrada")
    info.add_row("[bold]Pasta saída:[/]", str(target_dir))
    console.print(Panel(info, title="Gerando EPUB", border_style="green"))

    epubs = build_novel_volumes(
        novel=novel,
        chapters=chapters,
        output_dir=output_root,
        chapters_per_volume=args.por_volume,
        cover_bytes=cover_bytes,
    )

    console.print(f"\n[bold green]Pronto! {len(epubs)} volume(s) EPUB salvos em:[/] {target_dir}")
    for p in epubs:
        size_kb = math.ceil(p.stat().st_size / 1024)
        console.print(f"  [green]•[/] {p.name} [dim]({size_kb} KB)[/]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
