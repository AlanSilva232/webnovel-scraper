from __future__ import annotations

import argparse
import math
import sys
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import audiobook as audiobook_cli
import baixar
from scraper.audiobook import load_chapters_from_epub
from scraper.html_builder import build_novel_html_volumes
from scraper.models import ChapterContent, NovelInfo, safe_filename

console = Console()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="leitor.py",
        description=(
            "Exporta a novel como páginas HTML locais por volume (100 capítulos) "
            "para leitura e narração instantânea no Microsoft Edge ('Ler em voz alta')."
        ),
    )
    parser.add_argument(
        "origem",
        nargs="?",
        help="Caminho de um arquivo .epub, link da novel ou deixe vazio para escolher uma novel já baixada em .cache.",
    )
    parser.add_argument(
        "-v",
        "--por-volume",
        type=int,
        default=100,
        help="Quantidade de capítulos por arquivo HTML de volume (padrão: 100).",
    )
    parser.add_argument(
        "-i",
        "--inicio",
        type=int,
        default=1,
        help="Capítulo inicial (padrão: 1).",
    )
    parser.add_argument(
        "-f",
        "--fim",
        type=int,
        default=None,
        help="Capítulo final (padrão: até o último disponível).",
    )
    parser.add_argument(
        "-o",
        "--saida",
        default="output",
        help="Pasta base de saída (padrão: output).",
    )
    parser.add_argument(
        "--original",
        action="store_true",
        help="Usa os capítulos no idioma original do cache em vez da tradução PT-BR.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.por_volume < 1:
        console.print("[bold red]Erro:[/] --por-volume deve ser pelo menos 1.")
        return 1

    origem = (args.origem or "").strip()

    # If URL, delegate to baixar.py with --apenas-html (reusing cache automatically)
    if origem and urlparse(origem).scheme.startswith("http"):
        forward = [
            origem,
            "--apenas-html",
            "--por-volume",
            str(args.por_volume),
            "--inicio",
            str(args.inicio),
            "--saida",
            args.saida,
        ]
        if args.fim is not None:
            forward.extend(["--fim", str(args.fim)])
        if args.original:
            forward.append("--sem-traduzir")
        return baixar.main(forward)

    novel: NovelInfo
    chapters: list[ChapterContent]

    if origem:
        epub_path = Path(origem)
        if not epub_path.exists():
            console.print(f"[bold red]Erro:[/] arquivo não encontrado: {epub_path}")
            return 1
        with console.status("[cyan]Lendo capítulos do EPUB...[/]"):
            novel, chapters, _ = load_chapters_from_epub(epub_path)
    else:
        cached = audiobook_cli._discover_cached_novels()
        if not cached:
            console.print(
                "[yellow]Nenhuma novel encontrada em .cache/ ainda.[/]\n"
                "Use [bold].\\baixar.bat <link> --html[/] ou passe um arquivo .epub:\n"
                "  [cyan].\\leitor.bat \"output\\Minha Novel\\Vol. 01.epub\"[/]"
            )
            return 1

        if len(cached) == 1:
            chosen = cached[0]
            console.print(f"[dim]Novel encontrada no cache: [bold]{chosen['title']}[/][/]")
        else:
            tbl = Table(title="Novels já baixadas (.cache)")
            tbl.add_column("#", style="cyan")
            tbl.add_column("Título")
            tbl.add_column("PT-BR")
            tbl.add_column("Original")
            for idx, item in enumerate(cached, start=1):
                tbl.add_row(str(idx), item["title"], str(item["tr_count"]), str(item["orig_count"]))
            console.print(tbl)
            try:
                pick = console.input("[bold cyan]Escolha o número da novel (padrão 1):[/] ").strip() or "1"
                chosen = cached[int(pick) - 1]
            except (ValueError, IndexError, EOFError, KeyboardInterrupt):
                console.print("[red]Seleção inválida.[/]")
                return 1

        novel, chapters, _ = audiobook_cli._load_from_cache_entry(chosen, use_original=args.original)
        using_translated = (not args.original) and chosen["tr_dir"] is not None and chosen["tr_count"] > 0
        if using_translated:
            novel = replace(novel, language="pt")

    if not chapters:
        console.print("[bold red]Nenhum capítulo disponível para exportar.[/]")
        return 1

    start_idx = max(1, args.inicio)
    end_idx = args.fim if args.fim is not None else max(c.index for c in chapters)
    selected = [c for c in chapters if start_idx <= c.index <= end_idx]
    if not selected:
        console.print(f"[bold red]Nenhum capítulo encontrado no intervalo {start_idx}–{end_idx}.[/]")
        return 1

    output_root = Path(args.saida)
    leitor_dir = (output_root / safe_filename(novel.title, max_len=90) / "Leitor").resolve()

    info = Table(show_header=False, box=None, padding=(0, 1))
    info.add_row("[bold]Novel:[/]", novel.title)
    info.add_row("[bold]Idioma:[/]", "pt-BR" if novel.language.lower().startswith("pt") else novel.language)
    info.add_row("[bold]Capítulos:[/]", f"{len(selected)} ({selected[0].index}–{selected[-1].index})")
    info.add_row("[bold]Pasta saída:[/]", str(leitor_dir))
    console.print(Panel(info, title="Exportando Leitor HTML", border_style="cyan"))

    paths = build_novel_html_volumes(
        novel=novel,
        chapters=selected,
        output_dir=output_root,
        chapters_per_volume=args.por_volume,
    )

    console.print(f"\n[bold green]Pronto! {len(paths)} volume(s) HTML gerados em:[/] {leitor_dir}")
    for p in paths:
        size_kb = math.ceil(p.stat().st_size / 1024)
        console.print(f"  [green]•[/] {p.name} [dim]({size_kb} KB)[/]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
