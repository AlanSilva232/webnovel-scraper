from __future__ import annotations

import argparse
import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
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

from scraper.adapters import detect_adapter
from scraper.adapters.base import make_soup
from scraper.audiobook import DEFAULT_VOICE, VOICE_ALIASES, generate_audiobook_volumes, normalize_rate, resolve_voice
from scraper.cache import NovelCache, cache_key_from_url
from scraper.epub_builder import build_novel_volumes
from scraper.html_builder import build_novel_html_volumes
from scraper.http_client import BlockedError, FetchError, HttpClient
from scraper.models import ChapterContent, safe_filename
from scraper.translator import BaseTranslator, TranslationError, create_translator

console = Console()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="baixar.py",
        description="Baixa uma webnovel a partir do link, traduz automaticamente de EN para PT-BR e gera o Leitor HTML em volumes (e EPUB/Audiobook opcionais).",
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="Link da página principal da novel (se omitido, será pedido no terminal).",
    )
    parser.add_argument(
        "-v",
        "--por-volume",
        type=int,
        default=100,
        help="Quantidade de capítulos por volume EPUB (padrão: 100).",
    )
    parser.add_argument(
        "-i",
        "--inicio",
        type=int,
        default=1,
        help="Capítulo inicial para baixar (padrão: 1).",
    )
    parser.add_argument(
        "-f",
        "--fim",
        type=int,
        default=None,
        help="Capítulo final para baixar (padrão: até o último).",
    )
    parser.add_argument(
        "-d",
        "--delay",
        type=float,
        default=0.5,
        help="Pausa em segundos entre cada requisição (padrão: 0.5).",
    )
    parser.add_argument(
        "-o",
        "--saida",
        default="output",
        help="Pasta onde os EPUBs serão salvos (padrão: output).",
    )
    parser.add_argument(
        "--sem-traduzir",
        action="store_true",
        help="Desativa a tradução automática (mantém o idioma original).",
    )
    parser.add_argument(
        "--traduzir",
        action="store_true",
        help="Força a tradução para PT-BR mesmo se o idioma detectado for português.",
    )
    parser.add_argument(
        "--tradutor",
        choices=["google", "gemini"],
        default="google",
        help="Motor de tradução: 'google' (grátis, padrão) ou 'gemini' (API com qualidade literária).",
    )
    parser.add_argument(
        "--gemini-key",
        default=None,
        help="Chave da API do Gemini (opcional; também lê a variável de ambiente GEMINI_API_KEY).",
    )
    parser.add_argument(
        "--gemini-modelo",
        default="gemini-2.5-flash",
        help="Modelo do Gemini para tradução (padrão: gemini-2.5-flash).",
    )
    parser.add_argument(
        "--forcar",
        action="store_true",
        help="Ignora o cache local e baixa/traduz todos os capítulos novamente.",
    )
    parser.add_argument(
        "--audio",
        action="store_true",
        help="Gera também o audiobook em MP3 (1 por capítulo em pastas por volume) com vozes da Microsoft.",
    )
    parser.add_argument(
        "--apenas-audio",
        action="store_true",
        help="Gera apenas o audiobook em MP3, sem criar os arquivos EPUB.",
    )
    parser.add_argument(
        "--html",
        action="store_true",
        help="Gera o leitor HTML local por volume (já vem ativado por padrão).",
    )
    parser.add_argument(
        "--sem-html",
        action="store_true",
        help="Desativa a geração do leitor HTML local.",
    )
    parser.add_argument(
        "--apenas-html",
        action="store_true",
        help="Exporta apenas o leitor HTML local por volume, sem gerar EPUB nem áudio.",
    )
    parser.add_argument(
        "--epub",
        action="store_true",
        help="Gera também os arquivos EPUB por volume junto com o HTML.",
    )
    parser.add_argument(
        "--apenas-epub",
        action="store_true",
        help="Gera apenas os arquivos EPUB por volume (sem gerar HTML).",
    )
    parser.add_argument(
        "--voz",
        default="antonio",
        help=f"Voz Microsoft para o audiobook ({', '.join(VOICE_ALIASES.keys())} ou nome completo; padrão: antonio).",
    )
    parser.add_argument(
        "--velocidade",
        default="+0%",
        help="Velocidade da narração do audiobook, ex: +15%% ou 1.2x (padrão: +0%%).",
    )
    parser.add_argument(
        "-p",
        "--paralelo",
        type=int,
        default=4,
        help="Capítulos processados em paralelo no download/tradução e no modo --audio (padrão: 4).",
    )
    parser.add_argument(
        "--apenas-listar",
        action="store_true",
        help="Apenas mostra os dados da novel e o total de capítulos, sem baixar.",
    )
    return parser.parse_args(argv)


def _fetch_cover(cover_url: str | None, cache: NovelCache, http: HttpClient, force: bool) -> bytes | None:
    if not cover_url:
        return None
    if not force:
        cached = cache.load_cover()
        if cached:
            return cached[0]
    try:
        data, content_type = http.get_bytes(cover_url)
        ext = ".png" if "png" in content_type.lower() else ".jpg"
        cache.save_cover(data, ext=ext)
        return data
    except FetchError:
        return None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    url = (args.url or "").strip()
    if not url:
        try:
            url = console.input("[bold cyan]Cole o link da novel:[/] ").strip()
        except (EOFError, KeyboardInterrupt):
            return 1

    if not url or not urlparse(url).scheme.startswith("http"):
        console.print("[bold red]Erro:[/] informe uma URL válida começando com http:// ou https://.")
        return 1

    if args.por_volume < 1:
        console.print("[bold red]Erro:[/] --por-volume deve ser pelo menos 1.")
        return 1

    http = HttpClient(delay=args.delay)
    try:
        with console.status("[cyan]Analisando página da novel...[/]"):
            raw_html = http.get(url)
            soup = make_soup(raw_html)
            adapter = detect_adapter(url, soup)
            novel = adapter.get_novel_info(url, soup, http)

        if not novel.chapters:
            console.print(
                Panel(
                    f"[yellow]Nenhum capítulo encontrado automaticamente em:[/]\n{url}\n\n"
                    f"Adaptador usado: [bold]{adapter.name}[/]\n"
                    "Dica: confira se o link é a página principal da novel (com a lista de capítulos) "
                    "e se o site não carrega os capítulos exclusivamente via JavaScript.",
                    title="Sem capítulos",
                    border_style="yellow",
                )
            )
            return 1

        total_all = len(novel.chapters)
        start_idx = max(1, args.inicio)
        end_idx = min(total_all, args.fim) if args.fim is not None else total_all

        if start_idx > end_idx:
            console.print(
                f"[bold red]Erro:[/] intervalo inválido ({start_idx} a {end_idx}; total de capítulos: {total_all})."
            )
            return 1

        should_translate = (not args.sem_traduzir) and (args.traduzir or novel.language != "pt")
        translator: BaseTranslator | None = None
        if should_translate and not args.apenas_listar:
            translator = create_translator(
                engine=args.tradutor,
                gemini_api_key=args.gemini_key,
                gemini_model=args.gemini_modelo,
                delay=args.delay,
            )

        if should_translate:
            tr_label = f"Automática para PT-BR ({args.tradutor})"
        elif args.sem_traduzir and novel.language != "pt":
            tr_label = "Desativada (--sem-traduzir)"
        else:
            tr_label = "Não necessária (já está em PT)"

        selected_refs = [c for c in novel.chapters if start_idx <= c.index <= end_idx]
        est_volumes = len({((c.index - 1) // args.por_volume) + 1 for c in selected_refs})
        output_root = Path(args.saida)
        novel_output_dir = (output_root / safe_filename(novel.title, max_len=90)).resolve()

        want_audio = args.audio or args.apenas_audio
        if args.apenas_epub:
            want_html = False
            want_epub = True
            want_audio = False
        elif args.apenas_html:
            want_html = True
            want_epub = False
            want_audio = False
        elif args.apenas_audio:
            want_html = False
            want_epub = False
            want_audio = True
        else:
            want_html = (not args.sem_html) or args.html
            want_epub = args.epub

        info_table = Table(show_header=False, box=None, padding=(0, 1))
        info_table.add_row("[bold]Título:[/]", novel.title)
        info_table.add_row("[bold]Autor:[/]", novel.author)
        info_table.add_row("[bold]Idioma:[/]", novel.language.upper())
        info_table.add_row("[bold]Tradução:[/]", tr_label)
        info_table.add_row("[bold]Adaptador:[/]", adapter.name)
        info_table.add_row("[bold]Capítulos:[/]", f"{total_all} encontrados (baixando {start_idx}–{end_idx})")
        info_table.add_row(
            "[bold]Volumes:[/]",
            f"{est_volumes} volume(s) de até {args.por_volume} capítulos",
        )
        if want_html:
            info_table.add_row("[bold]Leitor HTML:[/]", f"Sim — {novel_output_dir / 'Leitor'}")
        if want_audio:
            info_table.add_row(
                "[bold]Audiobook:[/]",
                f"Sim — voz {resolve_voice(args.voz)} (velocidade {normalize_rate(args.velocidade)})",
            )
        info_table.add_row("[bold]Pasta saída:[/]", str(novel_output_dir))
        console.print(Panel(info_table, title="Novel encontrada", border_style="green"))

        if args.apenas_listar:
            preview = selected_refs[:5]
            console.print("\n[bold]Primeiros capítulos:[/]")
            for ch in preview:
                console.print(f"  {ch.index:04d}. {ch.title}")
            if len(selected_refs) > 5:
                last = selected_refs[-1]
                console.print("  ...")
                console.print(f"  {last.index:04d}. {last.title}")
            return 0

        cache_key = cache_key_from_url(url)
        cache = NovelCache(cache_key, novel_url=url)
        cache.save_novel(novel)

        epub_novel = novel
        if translator is not None:
            translated_desc = novel.description
            if novel.description:
                try:
                    with console.status("[cyan]Traduzindo sinopse para PT-BR...[/]"):
                        translated_desc = translator.translate_text(novel.description)
                except TranslationError:
                    pass
            epub_novel = replace(novel, description=translated_desc, language="pt")

        cover_bytes = _fetch_cover(novel.cover_url, cache, http, force=args.forcar)
        if cover_bytes:
            console.print("[dim]Capa carregada com sucesso.[/]")

        downloaded: list[ChapterContent] = []
        failed: list[tuple[int, str, str]] = []
        cache_hits = 0
        consecutive_failures = 0
        translated_variant = f"pt_{translator.engine_name}" if translator else None

        # Track volume buckets so we can flush each volume EPUB as soon as its 100 chapters finish
        vol_buckets: dict[int, list[ChapterContent]] = {}
        vol_expected_counts: dict[int, int] = {}
        for ch_ref in selected_refs:
            vnum = ((ch_ref.index - 1) // args.por_volume) + 1
            vol_expected_counts[vnum] = vol_expected_counts.get(vnum, 0) + 1
        vol_processed_counts: dict[int, int] = {}
        generated_epubs: list[Path] = []
        generated_htmls: list[Path] = []
        flushed_volumes: set[int] = set()

        def flush_volume(vnum: int) -> None:
            if not (want_epub or want_html):
                return
            chs = vol_buckets.get(vnum)
            if not chs or vnum in flushed_volumes:
                return
            chs = sorted(chs, key=lambda c: c.index)
            flushed_volumes.add(vnum)
            if want_html:
                hpaths = build_novel_html_volumes(
                    novel=epub_novel,
                    chapters=chs,
                    output_dir=output_root,
                    chapters_per_volume=args.por_volume,
                )
                generated_htmls.extend(hpaths)
                for p in hpaths:
                    size_kb = math.ceil(p.stat().st_size / 1024)
                    console.print(f"[green]✓ Volume HTML salvo:[/] {p.resolve()} [dim]({size_kb} KB)[/]")
            if want_epub:
                paths = build_novel_volumes(
                    novel=epub_novel,
                    chapters=chs,
                    output_dir=output_root,
                    chapters_per_volume=args.por_volume,
                    cover_bytes=cover_bytes,
                )
                generated_epubs.extend(paths)
                for p in paths:
                    size_kb = math.ceil(p.stat().st_size / 1024)
                    console.print(f"[green]✓ Volume EPUB salvo:[/] {p.resolve()} [dim]({size_kb} KB)[/]")

        progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TextColumn("[green]OK:{task.fields[ok]}[/] [red]Erros:{task.fields[err]}[/]"),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            console=console,
        )

        workers = max(1, args.paralelo)
        task_label = (
            f"Baixando e traduzindo ({translator.engine_name}, {workers}x)..."
            if translator
            else f"Baixando capítulos ({workers}x)..."
        )

        stop_event = threading.Event()
        blocked_notice: list[tuple[int, str]] = []
        blocked_lock = threading.Lock()

        def process_chapter(ch_ref):
            if stop_event.is_set():
                return ch_ref, None, None, False, False

            # 1. If translating, check translated cache first
            if translator and not args.forcar:
                cached_tr = cache.load_chapter(
                    ch_ref.index,
                    expected_url=ch_ref.url,
                    variant=translated_variant,
                )
                if cached_tr is not None:
                    return ch_ref, cached_tr, None, True, False

            # 2. Load original chapter from cache or scrape it
            original_ch: ChapterContent | None = None
            if not args.forcar:
                original_ch = cache.load_chapter(ch_ref.index, expected_url=ch_ref.url)
                if original_ch is not None and not translator:
                    return ch_ref, original_ch, None, True, False

            if original_ch is None:
                if stop_event.is_set():
                    return ch_ref, None, None, False, False
                try:
                    scraped = adapter.get_chapter(ch_ref, http)
                    if not scraped.html_body:
                        return ch_ref, None, "Conteúdo vazio", False, False
                    cache.save_chapter(scraped)
                    original_ch = scraped
                except BlockedError as exc:
                    stop_event.set()
                    with blocked_lock:
                        if not blocked_notice:
                            blocked_notice.append((ch_ref.index, str(exc)))
                    return ch_ref, None, str(exc), False, True
                except (FetchError, Exception) as exc:
                    return ch_ref, None, str(exc), False, False

            # 3. Translate if enabled
            if translator is not None:
                if stop_event.is_set():
                    return ch_ref, None, None, False, False
                try:
                    tr_ch = translator.translate_chapter(original_ch)
                    cache.save_chapter(tr_ch, variant=translated_variant)
                    return ch_ref, tr_ch, None, False, False
                except TranslationError as exc:
                    return ch_ref, None, f"Tradução: {exc}", False, False

            return ch_ref, original_ch, None, False, False

        with progress:
            task = progress.add_task(task_label, total=len(selected_refs), ok=0, err=0)

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(process_chapter, ch_ref) for ch_ref in selected_refs]
                for fut in as_completed(futures):
                    ch_ref, result_ch, err_msg, was_cached, was_blocked = fut.result()
                    if was_blocked:
                        if blocked_notice:
                            idx_b, msg_b = blocked_notice[0]
                            console.print(f"\n[bold red]Bloqueado no capítulo {idx_b}:[/] {msg_b}")
                            console.print(
                                "[yellow]Os capítulos já baixados foram salvos no cache. "
                                "Salvando volume com o que foi baixado até agora...[/]"
                            )
                            blocked_notice.clear()
                        for pending in futures:
                            pending.cancel()
                        break

                    if stop_event.is_set() and result_ch is None and err_msg is None:
                        continue

                    vnum = ((ch_ref.index - 1) // args.por_volume) + 1
                    if was_cached:
                        cache_hits += 1

                    if result_ch is not None:
                        downloaded.append(result_ch)
                        vol_buckets.setdefault(vnum, []).append(result_ch)
                        consecutive_failures = 0
                    else:
                        failed.append((ch_ref.index, ch_ref.title, err_msg or "Erro desconhecido"))
                        consecutive_failures += 1
                        if len(failed) <= 3:
                            console.print(f"[yellow]Falha no Cap. {ch_ref.index}:[/] {err_msg}")

                    vol_processed_counts[vnum] = vol_processed_counts.get(vnum, 0) + 1
                    progress.update(task, advance=1, ok=len(downloaded), err=len(failed))

                    if vol_processed_counts[vnum] >= vol_expected_counts[vnum]:
                        flush_volume(vnum)

                    if len(downloaded) == 0 and consecutive_failures >= 5:
                        stop_event.set()
                        console.print(
                            "\n[bold red]Interrompido:[/] os 5 primeiros capítulos falharam em sequência. "
                            "Confira o erro acima antes de continuar."
                        )
                        for pending in futures:
                            pending.cancel()
                        break

        downloaded.sort(key=lambda c: c.index)

        if cache_hits:
            console.print(f"[dim]{cache_hits} capítulo(s) reaproveitado(s) do cache local.[/]")

        if failed:
            console.print(f"[yellow]Aviso: {len(failed)} capítulo(s) falharam:[/]")
            for idx, title, err in failed[:10]:
                console.print(f"  [yellow]- Cap. {idx} ({title}):[/] {err}")
            if len(failed) > 10:
                console.print(f"  [yellow]... e mais {len(failed) - 10} falha(s).[/]")

        if not downloaded:
            console.print("[bold red]Nenhum capítulo disponível. Nenhum EPUB gerado.[/]")
            return 1

        # Flush any remaining partially downloaded volumes (e.g. after early stop/block)
        if want_epub or want_html:
            for vnum in sorted(vol_buckets):
                if vnum not in flushed_volumes:
                    flush_volume(vnum)

        if want_html:
            console.print(
                f"\n[bold green]Leitor HTML pronto! {len(generated_htmls)} volume(s) salvos em:[/] {novel_output_dir / 'Leitor'}"
            )
            if not want_epub:
                console.print(
                    "[dim]Dica: revise/edite os HTMLs se quiser e depois rode .\\gerar_epub.bat para gerar os arquivos EPUB.[/]"
                )
        if want_epub:
            console.print(
                f"[bold green]Pronto! {len(generated_epubs)} volume(s) EPUB salvos em:[/] {novel_output_dir}"
            )

        if want_audio:
            console.print()
            audio_ok = 0
            audio_skip = 0
            audio_err = 0
            audio_progress = Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                MofNCompleteColumn(),
                TextColumn("[green]OK:{task.fields[ok]}[/] [dim]Pulos:{task.fields[skip]}[/] [red]Erros:{task.fields[err]}[/]"),
                TimeElapsedColumn(),
                TimeRemainingColumn(),
                console=console,
            )
            with audio_progress:
                atask = audio_progress.add_task(
                    f"Narrando audiobook ({resolve_voice(args.voz)})...",
                    total=len(downloaded),
                    ok=0,
                    skip=0,
                    err=0,
                )

                def on_audio_progress(ch: ChapterContent, status: str, detail: str) -> None:
                    nonlocal audio_ok, audio_skip, audio_err
                    if status == "ok":
                        audio_ok += 1
                    elif status == "skipped":
                        audio_skip += 1
                    else:
                        audio_err += 1
                        if audio_err <= 5:
                            console.print(f"[yellow]Falha no áudio Cap. {ch.index}:[/] {detail}")
                    audio_progress.update(atask, advance=1, ok=audio_ok, skip=audio_skip, err=audio_err)

                audio_res = generate_audiobook_volumes(
                    novel=epub_novel,
                    chapters=downloaded,
                    output_dir=output_root,
                    chapters_per_volume=args.por_volume,
                    voice=args.voz,
                    rate=args.velocidade,
                    cover_bytes=cover_bytes,
                    concurrency=args.paralelo,
                    force=args.forcar,
                    on_progress=on_audio_progress,
                )

            console.print(
                f"[bold green]Audiobook pronto! {len(audio_res.generated)} MP3 novo(s)"
                + (f" ({len(audio_res.skipped)} já existente(s))" if audio_res.skipped else "")
                + f" em:[/] {audio_res.output_dir.resolve()}"
            )
        return 0

    except TranslationError as exc:
        console.print(f"[bold red]Erro de tradução:[/] {exc}")
        return 1
    except BlockedError as exc:
        console.print(f"[bold red]Acesso bloqueado:[/] {exc}")
        return 1
    except FetchError as exc:
        console.print(f"[bold red]Erro de rede:[/] {exc}")
        return 1
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrompido pelo usuário. O progresso salvo em .cache pode ser retomado rodando o comando novamente.[/]")
        return 130
    finally:
        http.close()


if __name__ == "__main__":
    sys.exit(main())
