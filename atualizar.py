from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import baixar
from scraper.http_client import HttpClient
from scraper.updater import (
    UpdateCheckResult,
    check_novel_update,
    discover_tracked_novels,
    search_supported_sites,
    volume_start_for_update,
)

console = Console()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="atualizar.py",
        description=(
            "Procura capítulos novos nas novels já baixadas pelos links salvos "
            "(com busca automática nos sites suportados quando não há link ou o link falha)."
        ),
    )
    parser.add_argument(
        "--baixar",
        action="store_true",
        help="Baixa automaticamente os capítulos novos de todas as novels sem perguntar.",
    )
    parser.add_argument(
        "--apenas-checar",
        action="store_true",
        help="Apenas mostra a tabela de atualizações e sai sem perguntar.",
    )
    parser.add_argument(
        "--buscar",
        metavar="TITULO",
        default=None,
        help="Busca uma novel pelo nome nos sites suportados e mostra onde encontrou e quantos capítulos tem.",
    )
    parser.add_argument(
        "--sem-busca",
        action="store_true",
        help="Não faz busca fallback em outros sites se o link salvo falhar.",
    )
    parser.add_argument(
        "-v",
        "--por-volume",
        type=int,
        default=100,
        help="Capítulos por volume ao baixar atualizações (padrão: 100).",
    )
    parser.add_argument(
        "-d",
        "--delay",
        type=float,
        default=0.5,
        help="Pausa base em segundos entre requisições (padrão: 0.5).",
    )
    parser.add_argument(
        "-p",
        "--paralelo",
        type=int,
        default=4,
        help="Capítulos processados em paralelo ao baixar atualizações (padrão: 4).",
    )
    parser.add_argument(
        "-o",
        "--saida",
        default="output",
        help="Pasta base de saída (padrão: output).",
    )
    parser.add_argument(
        "--epub",
        action="store_true",
        help="Ao baixar atualizações, gera também EPUB junto com o Leitor HTML.",
    )
    parser.add_argument(
        "--sem-traduzir",
        action="store_true",
        help="Mantém o idioma original ao baixar atualizações.",
    )
    parser.add_argument(
        "--tradutor",
        choices=["google", "gemini"],
        default="google",
        help="Motor de tradução ao baixar atualizações (padrão: google).",
    )
    parser.add_argument(
        "--cache-dir",
        default=".cache",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--biblioteca",
        default="biblioteca.json",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def _format_status(res: UpdateCheckResult) -> str:
    if res.status == "has_updates":
        if res.found_via_search:
            return f"[bold yellow]+{res.new_chapters} novos (via busca: {res.resolved_source})[/]"
        return f"[bold green]+{res.new_chapters} novos[/]"
    if res.status == "up_to_date":
        if res.found_via_search:
            return f"[cyan]Em dia (via busca: {res.resolved_source})[/]"
        return "[dim]Em dia[/]"
    if res.status == "not_found":
        return f"[red]Indisponível[/] [dim]({res.error[:50]})[/]"
    return f"[red]Erro[/] [dim]({res.error[:50]})[/]"


def _run_update_download(res: UpdateCheckResult, args: argparse.Namespace) -> int:
    if res.found_via_search:
        start_cap = res.novel.last_local_index + 1 if res.novel.last_local_index > 0 else 1
    else:
        start_cap = volume_start_for_update(res.novel.last_local_index, args.por_volume)

    cmd = [
        res.resolved_url,
        "--inicio",
        str(start_cap),
        "--por-volume",
        str(args.por_volume),
        "--delay",
        str(args.delay),
        "--paralelo",
        str(args.paralelo),
        "--saida",
        args.saida,
        "--tradutor",
        args.tradutor,
    ]
    if args.epub:
        cmd.append("--epub")
    if args.sem_traduzir:
        cmd.append("--sem-traduzir")

    console.print(
        f"\n[bold cyan]Atualizando:[/] {res.novel.title} "
        f"[dim](Cap. {start_cap}–{res.remote_chapters} via {res.resolved_url})[/]"
    )
    return baixar.main(cmd)


def _handle_manual_search(query: str, args: argparse.Namespace, http: HttpClient) -> int:
    with console.status(f"[cyan]Buscando '{query}' nos sites suportados...[/]"):
        candidates = search_supported_sites(query, http, min_similarity=0.55, max_inspect=6)

    if not candidates:
        console.print(f"[yellow]Nenhuma novel correspondente a '{query}' encontrada nos sites suportados.[/]")
        return 1

    tbl = Table(title=f"Resultados para: {query}")
    tbl.add_column("#", style="cyan")
    tbl.add_column("Site")
    tbl.add_column("Título")
    tbl.add_column("Capítulos", justify="right")
    tbl.add_column("Link")
    for idx, cand in enumerate(candidates, start=1):
        tbl.add_row(str(idx), cand.site, cand.title, str(cand.total_chapters), cand.url)
    console.print(tbl)

    if args.apenas_checar:
        return 0

    if args.baixar:
        chosen = candidates[0]
        return baixar.main([chosen.url, "--saida", args.saida, "--por-volume", str(args.por_volume)])

    try:
        ans = console.input("\n[bold cyan]Digite o número para baixar (ou Enter para sair):[/] ").strip()
    except (EOFError, KeyboardInterrupt):
        return 0

    if not ans:
        return 0
    try:
        chosen = candidates[int(ans) - 1]
    except (ValueError, IndexError):
        console.print("[red]Número inválido.[/]")
        return 1

    cmd = [
        chosen.url,
        "--por-volume",
        str(args.por_volume),
        "--delay",
        str(args.delay),
        "--paralelo",
        str(args.paralelo),
        "--saida",
        args.saida,
        "--tradutor",
        args.tradutor,
    ]
    if args.epub:
        cmd.append("--epub")
    if args.sem_traduzir:
        cmd.append("--sem-traduzir")
    return baixar.main(cmd)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    http = HttpClient(delay=args.delay)

    try:
        if args.buscar:
            return _handle_manual_search(args.buscar, args, http)

        novels = discover_tracked_novels(
            cache_dir=Path(args.cache_dir),
            output_dir=Path(args.saida),
            library_file=Path(args.biblioteca),
        )
        if not novels:
            console.print(
                Panel(
                    "Nenhuma novel baixada encontrada em [bold].cache/[/] ou [bold]output/[/].\n"
                    "Baixe uma novel primeiro com [cyan].\\baixar.bat <link>[/] ou busque pelo nome com "
                    "[cyan].\\atualizar.bat --buscar \"Nome da Novel\"[/].",
                    title="Sem novels salvas",
                    border_style="yellow",
                )
            )
            return 0

        results: list[UpdateCheckResult] = []
        for idx, novel in enumerate(novels, start=1):
            with console.status(f"[cyan]({idx}/{len(novels)}) Checando {novel.title}...[/]"):
                res = check_novel_update(
                    novel,
                    http,
                    allow_search_fallback=not args.sem_busca,
                )
                results.append(res)

        tbl = Table(title="Verificação de Atualizações")
        tbl.add_column("#", style="cyan")
        tbl.add_column("Novel")
        tbl.add_column("Site")
        tbl.add_column("Local", justify="right")
        tbl.add_column("No site", justify="right")
        tbl.add_column("Status")

        updatable: list[tuple[int, UpdateCheckResult]] = []
        for idx, res in enumerate(results, start=1):
            site_label = res.resolved_source or res.novel.source or "—"
            remote_label = str(res.remote_chapters) if res.remote_chapters > 0 else "—"
            tbl.add_row(
                str(idx),
                res.novel.title,
                site_label,
                str(res.novel.last_local_index or res.novel.local_chapters),
                remote_label,
                _format_status(res),
            )
            if res.status == "has_updates" and res.resolved_url:
                updatable.append((idx, res))

        console.print(tbl)

        for idx, res in enumerate(results, start=1):
            if res.found_via_search and res.resolved_url:
                console.print(
                    f"[dim]  #{idx} {res.novel.title}: link salvo indisponível ({res.error}) -> "
                    f"encontrado em {res.resolved_url}[/]"
                )

        if not updatable:
            console.print("\n[green]Todas as novels acessíveis estão em dia![/]")
            return 0

        if args.apenas_checar:
            return 0

        to_download: list[UpdateCheckResult] = []
        if args.baixar:
            to_download = [res for _, res in updatable]
        else:
            try:
                ans = console.input(
                    f"\n[bold cyan]{len(updatable)} novel(s) com capítulos novos. "
                    "Baixar agora? [S/n ou números ex: 1,2]:[/] "
                ).strip()
            except (EOFError, KeyboardInterrupt):
                return 0

            low = ans.lower()
            if low in ("", "s", "sim", "y", "yes"):
                to_download = [res for _, res in updatable]
            elif low in ("n", "nao", "não", "no"):
                return 0
            else:
                picked_nums: set[int] = set()
                for part in ans.replace(" ", ",").split(","):
                    if part.isdigit():
                        picked_nums.add(int(part))
                to_download = [res for idx, res in updatable if idx in picked_nums]

        if not to_download:
            console.print("[dim]Nenhuma atualização selecionada.[/]")
            return 0

        exit_code = 0
        for res in to_download:
            rc = _run_update_download(res, args)
            if rc != 0:
                exit_code = rc
        return exit_code

    except KeyboardInterrupt:
        console.print("\n[yellow]Verificação interrompida pelo usuário.[/]")
        return 130
    finally:
        http.close()


if __name__ == "__main__":
    sys.exit(main())
