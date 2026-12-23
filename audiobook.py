from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

import baixar
from scraper.audiobook import (
    DEFAULT_VOICE,
    VOICE_ALIASES,
    generate_audiobook_volumes,
    list_microsoft_voices,
    load_chapters_from_epub,
    normalize_rate,
    resolve_voice,
)
from scraper.cache import NovelCache
from scraper.models import ChapterContent, NovelInfo, safe_filename

console = Console()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="audiobook.py",
        description="Gera audiobooks em MP3 usando as vozes neurais da Microsoft (Edge TTS) a partir do cache, de um EPUB ou de um link.",
    )
    parser.add_argument(
        "origem",
        nargs="?",
        help="Caminho de um arquivo .epub, link da novel ou deixe vazio para escolher uma novel já baixada em .cache.",
    )
    parser.add_argument(
        "--voz",
        default="antonio",
        help=(
            f"Voz da Microsoft. Atalhos: {', '.join(VOICE_ALIASES.keys())} "
            f"ou nome completo (padrão: antonio -> {DEFAULT_VOICE})."
        ),
    )
    parser.add_argument(
        "--velocidade",
        default="+0%",
        help="Velocidade da narração, ex: +10%%, +20%%, -10%% ou 1.2x (padrão: +0%%).",
    )
    parser.add_argument(
        "-v",
        "--por-volume",
        type=int,
        default=100,
        help="Quantidade de capítulos por pasta de volume (padrão: 100).",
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
        "-p",
        "--paralelo",
        type=int,
        default=3,
        help="Capítulos convertidos em áudio simultaneamente (padrão: 3).",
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
    parser.add_argument(
        "--forcar",
        action="store_true",
        help="Recria os arquivos MP3 mesmo se já existirem.",
    )
    parser.add_argument(
        "--listar-vozes",
        action="store_true",
        help="Lista as vozes PT-BR e EN disponíveis da Microsoft e sai.",
    )
    return parser.parse_args(argv)


def _discover_cached_novels(cache_base: Path = Path(".cache")) -> list[dict]:
    if not cache_base.exists():
        return []
    found: list[dict] = []
    for folder in sorted(cache_base.iterdir()):
        if not folder.is_dir():
            continue
        novel_file = folder / "novel.json"
        if not novel_file.exists():
            continue
        try:
            data = json.loads(novel_file.read_text(encoding="utf-8"))
        except Exception:
            continue

        orig_dir = folder / "chapters"
        orig_count = len(list(orig_dir.glob("*.json"))) if orig_dir.exists() else 0

        tr_dirs = sorted(
            [d for d in folder.iterdir() if d.is_dir() and d.name.startswith("chapters_pt")],
            key=lambda d: len(list(d.glob("*.json"))),
            reverse=True,
        )
        best_tr_dir = tr_dirs[0] if tr_dirs else None
        tr_count = len(list(best_tr_dir.glob("*.json"))) if best_tr_dir else 0

        if orig_count == 0 and tr_count == 0:
            continue

        found.append(
            {
                "folder": folder,
                "title": data.get("title", folder.name),
                "author": data.get("author", "Desconhecido"),
                "orig_count": orig_count,
                "tr_dir": best_tr_dir,
                "tr_count": tr_count,
            }
        )
    return found


def _load_from_cache_entry(
    entry: dict, use_original: bool = False
) -> tuple[NovelInfo, list[ChapterContent], bytes | None]:
    folder: Path = entry["folder"]
    cache = NovelCache.__new__(NovelCache)
    cache.root = folder
    cache.chapters_dir = folder / "chapters"

    novel = cache.load_novel()
    if novel is None:
        raise RuntimeError(f"Não foi possível ler {folder / 'novel.json'}")

    cover_tuple = cache.load_cover()
    cover_bytes = cover_tuple[0] if cover_tuple else None

    if not use_original and entry["tr_dir"] is not None and entry["tr_count"] > 0:
        chapter_dir = entry["tr_dir"]
    else:
        chapter_dir = folder / "chapters"

    chapters: list[ChapterContent] = []
    for ch_file in sorted(chapter_dir.glob("*.json")):
        try:
            raw = json.loads(ch_file.read_text(encoding="utf-8"))
            if raw.get("html_body"):
                chapters.append(ChapterContent(**raw))
        except Exception:
            continue

    chapters.sort(key=lambda c: c.index)
    return novel, chapters, cover_bytes


def run_audiobook_generation(
    novel: NovelInfo,
    chapters: list[ChapterContent],
    output_dir: Path,
    chapters_per_volume: int,
    voice: str,
    rate: str,
    cover_bytes: bytes | None,
    concurrency: int,
    force: bool,
) -> int:
    resolved_voice = resolve_voice(voice)
    resolved_rate = normalize_rate(rate)
    audio_dir = (output_dir / safe_filename(novel.title, max_len=80) / "Audiobook").resolve()

    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_row("[bold]Novel:[/]", novel.title)
    table.add_row("[bold]Capítulos:[/]", f"{len(chapters)} ({chapters[0].index}–{chapters[-1].index})")
    table.add_row("[bold]Voz:[/]", resolved_voice)
    table.add_row("[bold]Velocidade:[/]", resolved_rate)
    table.add_row("[bold]Pasta saída:[/]", str(audio_dir))
    console.print(Panel(table, title="Gerando Audiobook (Microsoft TTS)", border_style="cyan"))

    ok_count = 0
    skip_count = 0
    err_count = 0

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TextColumn("[green]OK:{task.fields[ok]}[/] [dim]Pulos:{task.fields[skip]}[/] [red]Erros:{task.fields[err]}[/]"),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
    )

    with progress:
        task = progress.add_task("Narrando capítulos...", total=len(chapters), ok=0, skip=0, err=0)

        def on_progress(ch: ChapterContent, status: str, detail: str) -> None:
            nonlocal ok_count, skip_count, err_count
            if status == "ok":
                ok_count += 1
            elif status == "skipped":
                skip_count += 1
            else:
                err_count += 1
                if err_count <= 5:
                    console.print(f"[yellow]Falha no áudio Cap. {ch.index}:[/] {detail}")
            progress.update(task, advance=1, ok=ok_count, skip=skip_count, err=err_count)

        result = generate_audiobook_volumes(
            novel=novel,
            chapters=chapters,
            output_dir=output_dir,
            chapters_per_volume=chapters_per_volume,
            voice=resolved_voice,
            rate=resolved_rate,
            cover_bytes=cover_bytes,
            concurrency=concurrency,
            force=force,
            on_progress=on_progress,
        )

    if result.failed:
        console.print(f"[yellow]Aviso: {len(result.failed)} capítulo(s) falharam ao gerar áudio.[/]")

    total_ready = len(result.generated) + len(result.skipped)
    if total_ready == 0:
        console.print("[bold red]Nenhum arquivo de áudio foi gerado.[/]")
        return 1

    console.print(
        f"\n[bold green]Pronto! {len(result.generated)} MP3 novo(s)"
        + (f" ({len(result.skipped)} já existente(s))" if result.skipped else "")
        + f" salvos em:[/] {result.output_dir.resolve()}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.listar_vozes:
        with console.status("[cyan]Consultando vozes disponíveis da Microsoft...[/]"):
            pt_voices = list_microsoft_voices("pt-")
            en_voices = list_microsoft_voices("en-US")[:8]

        tbl = Table(title="Vozes Microsoft (Edge TTS)")
        tbl.add_column("Nome completo (--voz)", style="cyan")
        tbl.add_column("Idioma")
        tbl.add_column("Gênero")
        for v in [*pt_voices, *en_voices]:
            tbl.add_row(v["ShortName"], v["Locale"], v["Gender"])
        console.print(tbl)
        console.print("\n[dim]Atalhos disponíveis: antonio, francisca, thalita, andrew, ava, brian[/]")
        return 0

    origem = (args.origem or "").strip()

    # If URL, delegate to baixar.py with --audio
    if origem and urlparse(origem).scheme.startswith("http"):
        forward = [
            origem,
            "--audio",
            "--voz",
            args.voz,
            "--velocidade",
            args.velocidade,
            "--por-volume",
            str(args.por_volume),
            "--inicio",
            str(args.inicio),
            "--paralelo",
            str(args.paralelo),
            "--saida",
            args.saida,
        ]
        if args.fim is not None:
            forward.extend(["--fim", str(args.fim)])
        if args.original:
            forward.append("--sem-traduzir")
        if args.forcar:
            forward.append("--forcar")
        return baixar.main(forward)

    # Load from local EPUB or from .cache
    novel: NovelInfo
    chapters: list[ChapterContent]
    cover_bytes: bytes | None = None

    if origem:
        epub_path = Path(origem)
        if not epub_path.exists():
            console.print(f"[bold red]Erro:[/] arquivo não encontrado: {epub_path}")
            return 1
        with console.status("[cyan]Lendo capítulos do EPUB...[/]"):
            novel, chapters, cover_bytes = load_chapters_from_epub(epub_path)
    else:
        cached = _discover_cached_novels()
        if not cached:
            console.print(
                "[yellow]Nenhuma novel encontrada em .cache/ ainda.[/]\n"
                "Use [bold].\\baixar.bat <link> --audio[/] ou passe um arquivo .epub:\n"
                "  [cyan].\\audiobook.bat \"output\\Minha Novel\\Vol. 01.epub\"[/]"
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

        novel, chapters, cover_bytes = _load_from_cache_entry(chosen, use_original=args.original)

    if not chapters:
        console.print("[bold red]Nenhum capítulo disponível para narrar.[/]")
        return 1

    start_idx = max(1, args.inicio)
    end_idx = args.fim if args.fim is not None else max(c.index for c in chapters)
    selected = [c for c in chapters if start_idx <= c.index <= end_idx]
    if not selected:
        console.print(f"[bold red]Nenhum capítulo encontrado no intervalo {start_idx}–{end_idx}.[/]")
        return 1

    try:
        return run_audiobook_generation(
            novel=novel,
            chapters=selected,
            output_dir=Path(args.saida),
            chapters_per_volume=args.por_volume,
            voice=args.voz,
            rate=args.velocidade,
            cover_bytes=cover_bytes,
            concurrency=args.paralelo,
            force=args.forcar,
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrompido pelo usuário. Os MP3s já concluídos foram preservados; rode de novo para continuar.[/]")
        return 130


if __name__ == "__main__":
    sys.exit(main())
