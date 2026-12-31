"""Command-line interface for subtranslate."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.logging import RichHandler
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeElapsedColumn
from rich.prompt import Prompt
from rich.table import Table

from . import __version__
from .cache import RunLock
from .client import KeyPoolManager, LLMClient, fast_preflight_keys
from .config import (
    load_provider_config,
    parse_api_keys,
    parse_episode_filename,
    save_provider_config,
    slugify,
)
from .media import OptionalMediaHook
from .models import GlossaryEntry, RelationshipEntry
from .pipeline import PipelineOptions, run_episode_pipeline
from .show_vault import ShowVault, migrate_legacy_show
from .subtitles import subtitle_format, verify_subtitles

CONSOLE = Console(highlight=False)
LOG = logging.getLogger("subtranslate")

SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa"}
VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts"}
GENERATED_RE = re.compile(r"(?:_MY|\.partial|_translated_[^.]*)$", re.IGNORECASE)


def _configure_logging(log_path: Path | None = None, quiet: bool = False) -> list[logging.Handler]:
    handlers: list[logging.Handler] = []
    if not quiet:
        handlers.append(RichHandler(console=CONSOLE, show_path=False, markup=False))
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=handlers, force=True)
    for noisy in ("urllib3", "httpx", "httpcore", "faster_whisper", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return handlers


def _resolve_episode_routes(
    subtitle_path: Path,
    *,
    series: str | None,
    lang: str,
    output: Path | None,
    output_root: Path,
    limit: int | None,
) -> tuple[str, str, str, Path]:
    """Resolve (series_slug, display_name, episode_label, output_path)."""
    ep_info = parse_episode_filename(subtitle_path)
    display_name = str(ep_info["show_name"]) if ep_info else (series or subtitle_path.stem)
    if series:
        series_slug = slugify(series)
    else:
        series_slug = slugify(display_name)
    ep_num = ep_info["ep_num"] if ep_info else None
    ep_label = f"Ep {ep_num}" if ep_num is not None else subtitle_path.stem

    if output is not None:
        out_path = output.resolve()
    else:
        suffix = f"_first{limit}" if limit else ""
        lang_tag = "MY" if lang.strip().casefold() in {"burmese", "myanmar", "my"} else slugify(lang).upper()
        src_ext = subtitle_path.suffix.lower() if subtitle_path.suffix.lower() in {".ass", ".ssa"} else ".srt"
        if ep_num is not None:
            filename = f"{display_name} Ep {ep_num}{suffix}_{lang_tag}{src_ext}"
        else:
            filename = f"{subtitle_path.stem}{suffix}_{lang_tag}{src_ext}"
        out_path = (output_root / display_name / filename).resolve()

    if out_path == subtitle_path.resolve():
        raise ValueError("Output path cannot overwrite the source subtitle file")
    return series_slug, display_name, ep_label, out_path


def _load_rules_from_args(rules: list[str] | None, rules_file: Path | None) -> list[str]:
    collected: list[str] = []
    for item in rules or []:
        cleaned = item.strip()
        if cleaned and cleaned not in collected:
            collected.append(cleaned)
    if rules_file is not None:
        for line in Path(rules_file).read_text(encoding="utf-8-sig").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("#") and cleaned not in collected:
                collected.append(cleaned)
    return collected


def _print_summary(report: dict[str, Any]) -> None:
    if report.get("pass0_only"):
        CONSOLE.print(f"\n[bold green]Pass 0 complete![/bold green] Glossary locked at: {report['glossary_path']}")
        CONSOLE.print(f"Readable glossary: {report['glossary_readable_path']} ({report['glossary_count']} entries)")
        if report.get("episode_summary"):
            CONSOLE.print(f"Episode summary: {report['episode_summary']}")
        return

    table = Table(title="Translation Summary", show_header=False)
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value")
    table.add_row("Outputs", ", ".join(report.get("outputs", [])))
    table.add_row("Glossary", report.get("glossary_path", ""))
    table.add_row("Cues / Batches", f"{report['total_cues']} cues in {report['batches_count']} batch(es)")
    table.add_row(
        "Consistency",
        f"{report['normalized_cues']} normalized, {report['repaired_cues']} surgically repaired, "
        f"{report['remaining_glossary_warnings']} warning(s)",
    )
    usage = report.get("usage", {})
    table.add_row(
        "API Calls",
        f"{usage.get('calls', 0)} total (Pass0={usage.get('pass0_calls', 0)}, "
        f"Workers={usage.get('worker_calls', 0)}, Repair={usage.get('repair_calls', 0)}, "
        f"Retries={usage.get('retries', 0)}, 429s={usage.get('rate_limits', 0)})",
    )
    hit_pct = usage.get("cache_hit_rate", 0.0) * 100.0
    table.add_row(
        "Tokens",
        f"input={usage.get('prompt_tokens', 0):,} (cached={usage.get('cached_tokens', 0):,}, {hit_pct:.1f}%) | "
        f"output={usage.get('completion_tokens', 0):,} | total={usage.get('total_tokens', 0):,}",
    )
    if "estimated_cost_usd" in usage:
        table.add_row("Estimated Cost", f"${usage['estimated_cost_usd']:.5f} USD")
    CONSOLE.print(table)


def _run_single_episode(
    args: argparse.Namespace,
    subtitle_path: Path,
    secondary_path: Path | None,
    video_path: Path | None,
    *,
    shared_provider: Any | None = None,
    shared_pool: KeyPoolManager | None = None,
) -> tuple[int, dict[str, Any] | None]:
    provider = shared_provider or load_provider_config(
        config_path=args.config,
        base_url=args.base_url,
        model=args.model,
        pass0_model=args.pass0_model,
    )

    series_slug, display_name, ep_label, output_path = _resolve_episode_routes(
        subtitle_path,
        series=args.series,
        lang=args.lang,
        output=args.output,
        output_root=args.output_dir,
        limit=args.limit,
    )

    vault = ShowVault(args.shows_dir / series_slug, series_name=series_slug)
    profile_changed = False
    if vault.profile.display_name == vault.profile.series_name and display_name != series_slug:
        vault.profile.display_name = display_name
        profile_changed = True
    if args.source_lang:
        vault.profile.source_language = args.source_lang
        profile_changed = True
    if args.lang:
        vault.profile.target_language = args.lang
        profile_changed = True
    if args.name_style:
        vault.profile.name_style = args.name_style
        profile_changed = True
    if args.keep_burmese_punctuation:
        vault.profile.burmese_strip_punctuation = False
        profile_changed = True
    cli_rules = _load_rules_from_args(args.rule, args.rules_file)
    for r in cli_rules:
        if r not in vault.profile.custom_instructions:
            vault.profile.custom_instructions.append(r)
            profile_changed = True
    if profile_changed:
        vault.save_profile()

    owns_pool = shared_pool is None
    if shared_pool is not None:
        pool = shared_pool
    else:
        keys = provider.api_keys
        if not args.no_preflight:
            keys = fast_preflight_keys(provider.base_url, keys, provider.model)
        pool = KeyPoolManager(keys, strategy=args.key_strategy)

    client = LLMClient(
        provider.base_url,
        pool,
        timeout=args.timeout,
        retries=args.retries,
        json_mode=not args.no_json_mode,
        usage_log_path=args.cache.parent / "usage.jsonl",
    )

    media_hook: OptionalMediaHook | None = None
    effective_video_mode = args.video_mode
    if args.send_frames and effective_video_mode == "off":
        effective_video_mode = "keyframes"
    if (args.send_frames or args.asr) and video_path is None:
        raise ValueError("--send-frames and --asr require --video <path>")
    send_frames_active = bool(video_path is not None and effective_video_mode != "off")
    if video_path is not None and (send_frames_active or args.asr):
        media_hook = OptionalMediaHook(
            video_path,
            args.cache.parent / "media",
            video_mode=effective_video_mode,
            tiles_per_storyboard=args.storyboard_tiles,
            max_frames_per_batch=args.max_frames_per_batch,
            use_asr=args.asr,
            asr_model=args.asr_model,
            source_language=args.source_lang or vault.profile.source_language,
            ffmpeg=args.ffmpeg,
            ffprobe=args.ffprobe,
        )

    formats = list(args.formats)
    if subtitle_format(subtitle_path) == "ass" and "ass" not in formats:
        formats = ["ass"]
    elif output_path.suffix.lower().lstrip(".") not in formats:
        formats.append(output_path.suffix.lower().lstrip("."))

    options = PipelineOptions(
        subtitle_path=subtitle_path.resolve(),
        output_path=output_path,
        target_language=args.lang,
        source_language=args.source_lang or vault.profile.source_language,
        secondary_subtitle_path=secondary_path.resolve() if secondary_path else None,
        video_path=video_path.resolve() if video_path else None,
        encoding=args.encoding,
        secondary_encoding=args.secondary_encoding,
        formats=formats,
        limit=args.limit,
        batch_size=args.batch_size,
        max_batch_seconds=args.max_batch_seconds,
        scene_gap=args.scene_gap,
        prior_context_lines=args.prior_context_lines,
        next_context_lines=args.next_context_lines,
        concurrency=args.concurrency,
        model=provider.model,
        pass0_model=provider.pass0_model,
        run_pass0=not args.no_pass0,
        pass0_only=args.pass0_only,
        run_repair=not args.no_repair,
        force=args.force,
        track_speakers=not args.no_track_speakers,
        temperature=args.temperature,
        send_frames=send_frames_active,
        use_asr=args.asr,
        asr_model=args.asr_model,
        episode_label=ep_label,
        cache_path=args.cache,
        failure_dir=args.cache.parent / "failures",
        input_price_per_m=args.input_price if args.input_price is not None else provider.input_price_per_m,
        cached_input_price_per_m=args.cached_input_price if args.cached_input_price is not None else provider.cached_input_price_per_m,
        output_price_per_m=args.output_price if args.output_price is not None else provider.output_price_per_m,
    )

    progress = Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=CONSOLE,
        disable=args.quiet,
    )

    try:
        with RunLock(args.cache.with_suffix(".lock")):
            with RunLock(args.shows_dir / ".vault.lock"):
                with progress:
                    task_id = progress.add_task(f"Starting {subtitle_path.name}", total=100)

                    def _on_progress(done: int, total: int, msg: str) -> None:
                        progress.update(task_id, total=max(1, total), completed=done, description=msg)

                    report = run_episode_pipeline(
                        options=options,
                        vault=vault,
                        client=client,
                        media_hook=media_hook,
                        on_progress=_on_progress,
                    )
        if media_hook is not None and not args.keep_temp:
            media_hook.cleanup()
        if not args.quiet:
            _print_summary(report)
        return 0, report
    finally:
        if owns_pool:
            pool.close()


def _discover_batch_subtitles(
    directory: Path,
    secondary_dir: Path | None = None,
) -> list[tuple[Path, Path | None, Path | None]]:
    """Discover subtitle files (and optional matching videos / secondary subtitles) in episode order."""
    directory = directory.resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"Batch directory not found: {directory}")

    files = [p for p in directory.iterdir() if p.is_file()]
    subtitles = [
        p for p in files
        if p.suffix.casefold() in SUBTITLE_EXTS and not GENERATED_RE.search(p.stem)
    ]
    if not subtitles:
        raise ValueError(f"No primary subtitle files found in {directory}")

    videos = [p for p in files if p.suffix.casefold() in VIDEO_EXTS]
    sec_files: list[Path] = []
    if secondary_dir is not None:
        sec_resolved = secondary_dir.resolve()
        if not sec_resolved.is_dir() or sec_resolved == directory:
            raise ValueError("--secondary-dir must be a separate existing directory")
        sec_files = [p for p in sec_resolved.iterdir() if p.is_file() and p.suffix.casefold() in SUBTITLE_EXTS]

    def _match_optional(sub: Path, candidates: list[Path]) -> Path | None:
        exact = [p for p in candidates if p.stem.casefold() == sub.stem.casefold()]
        if len(exact) == 1:
            return exact[0]
        ep = parse_episode_filename(sub)
        if ep:
            by_ep = [p for p in candidates if parse_episode_filename(p) == ep]
            if len(by_ep) == 1:
                return by_ep[0]
        return None

    def _sort_key(path: Path) -> tuple[Any, ...]:
        ep = parse_episode_filename(path)
        natural = tuple((0, int(part)) if part.isdigit() else (1, part.casefold()) for part in re.split(r"(\d+)", path.name))
        return ((ep or {}).get("show_name", "").casefold(), (ep or {}).get("ep_num", 0), natural)

    jobs: list[tuple[Path, Path | None, Path | None]] = []
    for sub in sorted(subtitles, key=_sort_key):
        sec = _match_optional(sub, sec_files) if secondary_dir else None
        if secondary_dir and sec is None:
            raise ValueError(f"No matching secondary subtitle found for {sub.name}")
        vid = _match_optional(sub, videos)
        jobs.append((sub, sec, vid))
    return jobs


def _cmd_translate(args: argparse.Namespace) -> int:
    status, _report = _run_single_episode(args, args.subtitle, args.secondary, args.video)
    return status


def _cmd_batch(args: argparse.Namespace) -> int:
    jobs = _discover_batch_subtitles(args.directory, args.secondary_dir)
    LOG.info("Batch queue: %d episode(s) in sequential order", len(jobs))
    args.output = None

    # Preflight ONCE and share one sticky KeyPoolManager across all episodes in the series
    # to preserve dead-key/429 state, HTTP keep-alive connections, and prompt-cache affinity.
    provider = load_provider_config(
        config_path=args.config,
        base_url=args.base_url,
        model=args.model,
        pass0_model=args.pass0_model,
    )
    keys = provider.api_keys
    if not args.no_preflight:
        keys = fast_preflight_keys(provider.base_url, keys, provider.model)
    shared_pool = KeyPoolManager(keys, strategy=args.key_strategy)

    total_calls = 0
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    try:
        for idx, (sub, sec, vid) in enumerate(jobs, 1):
            LOG.info("=== Episode %d/%d: %s ===", idx, len(jobs), sub.name)
            status, report = _run_single_episode(
                args, sub, sec, vid, shared_provider=provider, shared_pool=shared_pool
            )
            if report and isinstance(report.get("usage"), dict):
                u = report["usage"]
                total_calls += int(u.get("calls", 0))
                total_prompt += int(u.get("prompt_tokens", 0))
                total_cached += int(u.get("cached_tokens", 0))
                total_completion += int(u.get("completion_tokens", 0))
            if status != 0:
                return status
    finally:
        shared_pool.close()

    LOG.info(
        "Batch complete: %d episode(s) | total calls=%d | input=%s (cached=%s) | output=%s",
        len(jobs),
        total_calls,
        f"{total_prompt:,}",
        f"{total_cached:,}",
        f"{total_completion:,}",
    )
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    base_url = Prompt.ask("OpenAI-compatible Base URL", default="https://api.openai.com/v1").strip()
    model = Prompt.ask("Default translation model", default="gemini-2.5-flash").strip()
    pass0_model = Prompt.ask("Pass 0 glossary model (Enter to reuse default)", default="").strip() or None
    keys: list[str] = []
    CONSOLE.print("Enter API keys one at a time (press Enter on an empty line when finished):")
    n = 1
    while True:
        val = getpass.getpass(f"  API Key {n}: ").strip()
        if not val:
            break
        parsed = parse_api_keys(val)
        for k in parsed:
            if k not in keys:
                keys.append(k)
        n += 1
    if not keys:
        raise ValueError("No API keys entered; configuration unchanged")
    save_provider_config(args.config, base_url, keys, model, pass0_model=pass0_model)
    CONSOLE.print(f"[green]Saved {len(keys)} key(s) and model '{model}' to {args.config}[/green]")
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    series_slug = slugify(args.series)
    vault = ShowVault(args.shows_dir / series_slug, series_name=series_slug)
    changed = False

    if args.name_style:
        vault.profile.name_style = args.name_style
        changed = True
    if args.source_lang is not None:
        vault.profile.source_language = args.source_lang
        changed = True
    if args.target_lang is not None:
        vault.profile.target_language = args.target_lang
        changed = True
    if args.era is not None:
        vault.profile.era_setting = args.era
        changed = True
    if args.tone is not None:
        vault.profile.tone_style = args.tone
        changed = True
    if args.synopsis is not None:
        vault.profile.synopsis = args.synopsis
        changed = True
    if args.genre:
        vault.profile.genre = [g.strip() for g in args.genre if g.strip()]
        changed = True
    if args.burmese_punctuation is not None:
        vault.profile.burmese_strip_punctuation = args.burmese_punctuation == "strip"
        changed = True
    if args.clear_rules:
        vault.profile.custom_instructions = []
        changed = True
    for rule in _load_rules_from_args(args.add_rule, args.rules_file):
        if rule not in vault.profile.custom_instructions:
            vault.profile.custom_instructions.append(rule)
            changed = True

    if changed:
        vault.save_profile()
        CONSOLE.print(f"[green]Updated profile: {vault.profile_path}[/green]")

    CONSOLE.print(json.dumps(vault.profile.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_glossary(args: argparse.Namespace) -> int:
    series_slug = slugify(args.series)
    vault = ShowVault(args.shows_dir / series_slug, series_name=series_slug)

    if args.action == "list":
        table = Table(title=f"Glossary — {vault.profile.display_name} ({vault.profile.name_style})")
        table.add_column("Canonical")
        table.add_column("Target", style="bold green")
        table.add_column("Cat")
        table.add_column("Pronouns")
        table.add_column("Aliases")
        table.add_column("Never Use", style="red")
        for e in vault.glossary.entries:
            p_bits = [x for x in (e.gender, e.self_pronoun, e.polite_particle) if x]
            table.add_row(
                e.canonical,
                e.target,
                e.category,
                " / ".join(p_bits),
                ", ".join(e.aliases[:5]),
                ", ".join(e.never_use[:4]),
            )
        CONSOLE.print(table)
        if vault.glossary.relationships:
            rtable = Table(title="Locked Relationships & Pair Pronouns")
            rtable.add_column("Pair")
            rtable.add_column("Relation")
            rtable.add_column("Auth")
            rtable.add_column("Self")
            rtable.add_column("Address", style="bold cyan")
            rtable.add_column("Particle")
            for rel in vault.glossary.relationships:
                rtable.add_row(
                    f"{rel.source} -> {rel.target}",
                    rel.relation,
                    rel.authority,
                    rel.speaker_pronoun,
                    rel.listener_address,
                    rel.polite_particle,
                )
            CONSOLE.print(rtable)
        return 0

    if args.action == "set":
        if not args.canonical or not args.target:
            raise ValueError("glossary set requires <canonical> and <target>")
        entry = GlossaryEntry(
            canonical=args.canonical,
            target=args.target,
            category=args.category or "character",
            aliases=list(args.alias or []),
            never_use=list(args.never_use or []),
            notes=args.notes or "",
            locked=True,
            gender=args.gender or "",
            self_pronoun=args.self_pronoun or "",
            polite_particle=args.polite_particle or "",
        )
        saved, action = vault.glossary.upsert_entry(entry, overwrite_locked=True)
        vault.save_glossary()
        CONSOLE.print(f"[green]Glossary entry {action}: {saved.canonical} => {saved.target}[/green]")
        return 0

    if args.action == "rel":
        if not args.canonical or not args.target:
            raise ValueError("glossary rel requires <source> <target> --relation <relation>")
        rel = RelationshipEntry.from_dict(
            {
                "source": args.canonical,
                "target": args.target,
                "relation": args.relation or "related",
                "authority": args.authority or "Unknown",
                "speaker_pronoun": args.self_pronoun or "",
                "listener_address": args.address or "",
                "polite_particle": args.polite_particle or "",
                "forbidden_pronouns": list(args.forbid_pronoun or []),
                "speech_note": args.notes or "",
                "locked": True,
            }
        )
        if args.allow_informal:
            rel.forbid_informal = False
        vault.glossary.upsert_relationship(rel, overwrite_locked=True)
        vault.save_glossary()
        CONSOLE.print(
            f"[green]Locked relationship: {rel.source} -> {rel.target} "
            f"(self={rel.speaker_pronoun or '-'}, address={rel.listener_address or '-'}, particle={rel.polite_particle or '-'})[/green]"
        )
        return 0

    if args.action == "remove":
        if not args.canonical:
            raise ValueError("glossary remove requires <canonical>")
        before = len(vault.glossary.entries)
        vault.glossary.entries = [e for e in vault.glossary.entries if e.canonical.casefold() != args.canonical.casefold()]
        if len(vault.glossary.entries) == before:
            CONSOLE.print(f"[yellow]No entry found matching '{args.canonical}'[/yellow]")
            return 1
        vault.save_glossary()
        CONSOLE.print(f"[green]Removed '{args.canonical}' from glossary[/green]")
        return 0

    if args.action == "export":
        dest = Path(args.dest or (vault.directory / f"glossary_{series_slug}.txt"))
        vault.glossary.export_readable(dest)
        CONSOLE.print(f"[green]Exported readable glossary to {dest}[/green]")
        return 0

    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    report = verify_subtitles(
        args.source,
        args.translated,
        language=args.lang,
        limit=args.limit,
        strip_burmese_punctuation=not args.keep_burmese_punctuation,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["structurally_valid"] else 1


def _cmd_migrate(args: argparse.Namespace) -> int:
    summary = migrate_legacy_show(args.legacy_show_dir, args.shows_dir, args.legacy_output_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    try:
        from .web import run_server
    except ImportError as exc:
        raise RuntimeError(
            f"Web UI dependencies are missing ({exc}). Install them with: pip install -e \".[ui]\""
        ) from exc
    run_server(
        host=args.host,
        port=args.port,
        config_path=args.config,
        shows_dir=args.shows_dir,
        output_dir=args.output_dir,
        cache_path=args.cache,
        open_browser=not args.no_browser,
    )
    return 0


def _add_common_translate_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--lang", default="Burmese", help="Target language (e.g. Burmese, English, Thai, Japanese, Spanish)")
    sub.add_argument("--source-lang", default="", help="Source language code (e.g. ko, ja, zh, th, en)")
    sub.add_argument("--series", help="Show/series identifier (auto-detected from filename if omitted)")
    sub.add_argument("--name-style", choices=("transliterate", "english", "keep_original", "custom"), help="Proper-noun naming style")
    sub.add_argument("--rule", action="append", help="Custom translation instruction (repeatable; commas preserved verbatim)")
    sub.add_argument("--rules-file", type=Path, help="Text file of custom translation instructions (one rule per line)")
    sub.add_argument("--keep-burmese-punctuation", action="store_true", help="Allow ။, ?, ! in Burmese output")
    sub.add_argument("--config", type=Path, default=Path("api_config.env"), help="Path to API env config file")
    sub.add_argument("--model", help="Override translation model")
    sub.add_argument("--pass0-model", help="Override Pass 0 glossary model")
    sub.add_argument("--base-url", help="Override OpenAI-compatible base URL")
    sub.add_argument("--shows-dir", type=Path, default=Path("shows"), help="Directory for persistent show vaults")
    sub.add_argument("--output-dir", type=Path, default=Path("output"), help="Default root directory for translated outputs")
    sub.add_argument("--cache", type=Path, default=Path(".cache/translation_cache.json"), help="Resumable cache path")
    sub.add_argument("--formats", nargs="+", choices=("srt", "vtt", "ass"), default=["srt", "vtt"])
    sub.add_argument("--encoding", default="utf-8-sig")
    sub.add_argument("--secondary-encoding", default="utf-8-sig")
    sub.add_argument("--batch-size", type=int, default=30, help="Target cues per API batch (default: 30)")
    sub.add_argument("--max-batch-seconds", type=float, default=180.0)
    sub.add_argument("--scene-gap", type=float, default=10.0, help="Silence gap (seconds) triggering a scene batch split")
    sub.add_argument("--prior-context-lines", type=int, default=5)
    sub.add_argument("--next-context-lines", type=int, default=3)
    sub.add_argument("--concurrency", type=int, default=4, help="Concurrent worker batches (default: 4 for cache locality)")
    sub.add_argument("--key-strategy", choices=("sticky", "round-robin"), default="sticky")
    sub.add_argument("--timeout", type=int, default=180)
    sub.add_argument("--retries", type=int, default=3)
    sub.add_argument("--temperature", type=float, default=0.2)
    sub.add_argument("--limit", type=int, help="Translate only the first N cues (for quick test runs)")
    sub.add_argument("--no-pass0", action="store_true", help="Skip Pass 0 glossary extraction")
    sub.add_argument("--pass0-only", action="store_true", help="Run Pass 0 to lock/export glossary.json and stop before translating")
    sub.add_argument("--no-repair", action="store_true", help="Disable Pass 2 surgical LLM consistency repair")
    sub.add_argument("--force", action="store_true", help="Ignore cached Pass 0 and cue translations and re-translate from scratch")
    sub.add_argument("--track-speakers", action="store_true", help="Include compact speaker/listener tags in output JSON (default: ON)")
    sub.add_argument("--no-track-speakers", action="store_true", help="Disable speaker/listener tags for absolute minimal output tokens")
    sub.add_argument("--no-json-mode", action="store_true")
    sub.add_argument("--no-preflight", action="store_true")
    # Smart video & audio options (automatically uses 1 storyboard grid per batch when --video is provided!)
    sub.add_argument(
        "--video-mode",
        choices=("storyboard", "keyframes", "off"),
        default="storyboard",
        help="When --video is provided: 'storyboard' sends 1 cue-labeled grid/batch (default, ~22x cheaper), 'keyframes' sends separate frames, 'off' disables frames",
    )
    sub.add_argument("--storyboard-tiles", type=int, default=6, help="Number of labeled frames stitched into each batch storyboard grid (default: 6)")
    sub.add_argument("--send-frames", action="store_true", help="Compatibility flag; enabled automatically in storyboard mode whenever --video is provided")
    sub.add_argument("--max-frames-per-batch", type=int, default=2, help="Frames per batch when --video-mode keyframes")
    sub.add_argument("--asr", action="store_true", help="Opt-in: run local Whisper ASR on --video")
    sub.add_argument("--asr-model", default="small")
    sub.add_argument("--ffmpeg", help="Explicit path to ffmpeg executable")
    sub.add_argument("--ffprobe", help="Explicit path to ffprobe executable")
    sub.add_argument("--keep-temp", action="store_true")
    # Optional pricing for live cost display
    sub.add_argument("--input-price", type=float, help="Input price USD per 1M tokens")
    sub.add_argument("--cached-input-price", type=float, help="Cached input price USD per 1M tokens")
    sub.add_argument("--output-price", type=float, help="Output price USD per 1M tokens")
    sub.add_argument("--log", type=Path, default=Path(".cache/subtranslate.log"))
    sub.add_argument("--quiet", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="subtranslate",
        description="Cost-optimized, glossary-consistent LLM subtitle translator",
    )
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = root.add_subparsers(dest="command", required=True)

    # translate
    p_tr = subparsers.add_parser("translate", help="Translate one subtitle file (SRT, VTT, ASS/SSA)")
    p_tr.add_argument("subtitle", type=Path, help="Primary subtitle path (.srt, .vtt, .ass, .ssa)")
    p_tr.add_argument("--secondary", type=Path, help="Optional secondary source-language subtitle")
    p_tr.add_argument("--video", type=Path, help="Optional video file (only needed with --send-frames or --asr)")
    p_tr.add_argument("--output", type=Path, help="Explicit output path")
    _add_common_translate_flags(p_tr)
    p_tr.set_defaults(func=_cmd_translate)

    # batch
    p_batch = subparsers.add_parser("batch", help="Translate all episodes in a folder sequentially")
    p_batch.add_argument("directory", type=Path, help="Folder containing episode subtitles (and optional videos)")
    p_batch.add_argument("--secondary-dir", type=Path, help="Optional folder of matching secondary subtitles")
    _add_common_translate_flags(p_batch)
    p_batch.set_defaults(func=_cmd_batch)

    # setup
    p_setup = subparsers.add_parser("setup", help="Interactively configure API keys, base URL, and model")
    p_setup.add_argument("--config", type=Path, default=Path("api_config.env"))
    p_setup.set_defaults(func=_cmd_setup)

    # show
    p_show = subparsers.add_parser("show", help="View or edit show profile and custom translation instructions")
    p_show.add_argument("series", help="Show name or slug")
    p_show.add_argument("--shows-dir", type=Path, default=Path("shows"))
    p_show.add_argument("--name-style", choices=("transliterate", "english", "keep_original", "custom"))
    p_show.add_argument("--source-lang")
    p_show.add_argument("--target-lang")
    p_show.add_argument("--era")
    p_show.add_argument("--tone")
    p_show.add_argument("--synopsis")
    p_show.add_argument("--genre", nargs="+")
    p_show.add_argument("--burmese-punctuation", choices=("strip", "keep"))
    p_show.add_argument("--add-rule", action="append", help="Add one custom translation rule (never comma-split)")
    p_show.add_argument("--rules-file", type=Path)
    p_show.add_argument("--clear-rules", action="store_true")
    p_show.set_defaults(func=_cmd_show)

    # glossary
    p_gl = subparsers.add_parser("glossary", help="Inspect or edit a show's locked cross-episode glossary & pronouns")
    p_gl.add_argument("series", help="Show name or slug")
    p_gl.add_argument("action", choices=("list", "set", "rel", "remove", "export"))
    p_gl.add_argument("canonical", nargs="?", help="Canonical name (for set/remove) or source character (for rel)")
    p_gl.add_argument("target", nargs="?", help="Locked target spelling (for set) or target character (for rel)")
    p_gl.add_argument("--category", choices=("character", "place", "faction", "title", "term"))
    p_gl.add_argument("--alias", action="append", help="Source alias or OCR typo (repeatable)")
    p_gl.add_argument("--never-use", action="append", help="Forbidden spelling variant (repeatable)")
    p_gl.add_argument("--gender", choices=("male", "female", "unknown"), help="Character gender (for set)")
    p_gl.add_argument("--self-pronoun", dest="self_pronoun", help="Locked self-pronoun in target language (e.g. ကျွန်တော်, ผม, 私, yo)")
    p_gl.add_argument("--address", help="Locked listener address term (for rel, e.g. နောင်တော်, คุณ, usted)")
    p_gl.add_argument("--polite-particle", dest="polite_particle", help="Locked polite particle/marker (e.g. ဗျာ, ครับ, ค่ะ)")
    p_gl.add_argument("--forbid-pronoun", action="append", help="Explicitly forbidden pronoun for this pair in any language (repeatable)")
    p_gl.add_argument("--relation", help="Relationship label (for rel, e.g. 'younger brother', 'subordinate')")
    p_gl.add_argument("--authority", choices=("Superior", "Subordinate", "Equal", "Unknown"), help="Source authority (for rel)")
    p_gl.add_argument("--allow-informal", action="store_true", help="Allow informal pronouns on this pair even if Subordinate")
    p_gl.add_argument("--notes", default="")
    p_gl.add_argument("--dest", type=Path, help="Export destination path (for export)")
    p_gl.add_argument("--shows-dir", type=Path, default=Path("shows"))
    p_gl.set_defaults(func=_cmd_glossary)

    # verify
    p_ver = subparsers.add_parser("verify", help="Verify translated subtitle timing, coverage, and punctuation")
    p_ver.add_argument("source", type=Path)
    p_ver.add_argument("translated", type=Path)
    p_ver.add_argument("--lang", default="Burmese")
    p_ver.add_argument("--limit", type=int)
    p_ver.add_argument("--keep-burmese-punctuation", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    # migrate
    p_mig = subparsers.add_parser("migrate", help="Migrate a legacy translating.py show folder to the new ShowVault format")
    p_mig.add_argument("legacy_show_dir", type=Path, help="Path to old shows/<Show> folder")
    p_mig.add_argument("--legacy-output-dir", type=Path, help="Optional old output/<Show> folder to import *_character_names.txt")
    p_mig.add_argument("--shows-dir", type=Path, default=Path("shows"))
    p_mig.set_defaults(func=_cmd_migrate)

    # ui
    p_ui = subparsers.add_parser("ui", help="Launch the local subtranslate desktop web workbench")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    p_ui.add_argument("--config", type=Path, default=Path("api_config.env"))
    p_ui.add_argument("--shows-dir", type=Path, default=Path("shows"))
    p_ui.add_argument("--output-dir", type=Path, default=Path("output"))
    p_ui.add_argument("--cache", type=Path, default=Path(".cache/translation_cache.json"))
    p_ui.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically")
    p_ui.set_defaults(func=_cmd_ui)

    return root


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    created_handlers: list[logging.Handler] = []
    if hasattr(args, "log"):
        created_handlers = _configure_logging(args.log, quiet=getattr(args, "quiet", False))
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        LOG.warning("Interrupted. Completed progress is cached; rerun the same command to resume.")
        return 130
    except Exception as exc:
        CONSOLE.print(f"[bold red]Error:[/bold red] {exc}", markup=True)
        return 1
    finally:
        root_logger = logging.getLogger()
        for handler in created_handlers:
            root_logger.removeHandler(handler)
            try:
                handler.close()
            except OSError:
                pass
