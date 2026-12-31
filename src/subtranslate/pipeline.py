"""End-to-end 3-pass subtitle translation pipeline (Pass 0 Glossary -> Pass 1 Batches -> Pass 2 Audit/Repair)."""

from __future__ import annotations

import logging
import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .batching import build_dialogue_batches, heuristic_split_pairs
from .cache import TranslationCache
from .client import LLMClient, ProviderError, validate_translation_response
from .language_rules import detect_source_register, infer_script_language, normalize_language_code
from .models import Cue, TranslationResult, UsageSummary
from .prompts import (
    PROMPT_VERSION,
    build_pass0_messages,
    build_repair_messages,
    build_worker_system_prompt,
    build_worker_user_content,
)
from .show_vault import ShowVault
from .subtitles import (
    align_secondary,
    clean_pass0_cues,
    digest,
    export_subtitles,
    file_identity,
    parse_subtitles,
    verify_subtitles,
)

LOG = logging.getLogger("subtranslate")


@dataclass
class PipelineOptions:
    """Runtime options for translating one episode."""

    subtitle_path: Path
    output_path: Path
    target_language: str = "Burmese"
    source_language: str = ""
    secondary_subtitle_path: Path | None = None
    video_path: Path | None = None
    encoding: str = "utf-8-sig"
    secondary_encoding: str = "utf-8-sig"
    formats: list[str] = field(default_factory=lambda: ["srt", "vtt"])
    limit: int | None = None
    batch_size: int = 30
    max_batch_seconds: float = 180.0
    scene_gap: float = 10.0
    prior_context_lines: int = 5
    next_context_lines: int = 3
    concurrency: int = 4
    model: str = ""
    pass0_model: str = ""
    run_pass0: bool = True
    pass0_only: bool = False
    run_repair: bool = True
    max_repair_cues: int = 60
    force: bool = False
    track_speakers: bool = False
    temperature: float | None = 0.2
    send_frames: bool = False
    use_asr: bool = False
    asr_model: str = "small"
    episode_label: str = ""
    cache_path: Path = Path(".cache/translation_cache.json")
    failure_dir: Path = Path(".cache/failures")
    input_price_per_m: float | None = None
    cached_input_price_per_m: float | None = None
    output_price_per_m: float | None = None


def validate_pass0_payload(payload: Any) -> dict[str, Any]:
    """Normalize a Pass 0 glossary & episode arc JSON response."""
    if not isinstance(payload, dict):
        raise ValueError("Pass 0 response must be a JSON object")
    summary = str(payload.get("episode_summary") or payload.get("summary") or "").strip()
    raw_glossary = payload.get("glossary") or []
    if not isinstance(raw_glossary, list):
        raise ValueError("Pass 0 'glossary' field must be an array")
    cleaned_glossary: list[dict[str, Any]] = []
    for item in raw_glossary:
        if not isinstance(item, dict):
            continue
        canonical = str(item.get("canonical") or item.get("name") or "").strip()
        target = str(item.get("target") or item.get("translation") or "").strip()
        if not canonical or not target:
            continue
        aliases = [
            str(a).strip()
            for a in (item.get("aliases") or [])
            if isinstance(a, str) and str(a).strip() and str(a).strip() != canonical
        ]
        cleaned_glossary.append(
            {
                "canonical": canonical,
                "target": target,
                "category": str(item.get("category") or "character").strip().casefold(),
                "aliases": list(dict.fromkeys(aliases)),
                "notes": str(item.get("notes") or "").strip(),
                "gender": str(item.get("gender") or "").strip().casefold(),
                "self_pronoun": str(item.get("self_pronoun") or "").strip(),
                "polite_particle": str(item.get("polite_particle") or "").strip(),
            }
        )

    raw_rels = payload.get("relationships") or []
    cleaned_rels: list[dict[str, Any]] = []
    if isinstance(raw_rels, list):
        for rel in raw_rels:
            if not isinstance(rel, dict):
                continue
            src = str(rel.get("source") or "").strip()
            tgt = str(rel.get("target") or "").strip()
            relation = str(rel.get("relation") or rel.get("relation_to_target") or "").strip()
            if src and tgt and relation and src != tgt:
                entry_rel: dict[str, Any] = {
                    "source": src,
                    "target": tgt,
                    "relation": relation,
                    "authority": str(rel.get("authority") or rel.get("authority_status") or "Unknown").strip(),
                    "speaker_pronoun": str(rel.get("speaker_pronoun") or rel.get("burmese_speaker_pronoun") or "").strip(),
                    "listener_address": str(rel.get("listener_address") or rel.get("burmese_listener_address") or "").strip(),
                    "polite_particle": str(rel.get("polite_particle") or "").strip(),
                    "speech_note": str(rel.get("speech_note") or "").strip(),
                }
                if "forbid_informal" in rel:
                    entry_rel["forbid_informal"] = bool(rel.get("forbid_informal"))
                cleaned_rels.append(entry_rel)

    raw_updates = payload.get("relationship_updates") or []
    cleaned_updates: list[dict[str, Any]] = []
    if isinstance(raw_updates, list):
        for upd in raw_updates:
            if not isinstance(upd, dict):
                continue
            src = str(upd.get("source") or "").strip()
            tgt = str(upd.get("target") or "").strip()
            relation = str(upd.get("relation") or upd.get("relation_to_target") or "").strip()
            reason = str(upd.get("reason") or "").strip()
            ev_cue = upd.get("evidence_cue")
            if src and tgt and relation and reason and src != tgt and isinstance(ev_cue, int) and not isinstance(ev_cue, bool):
                entry_upd: dict[str, Any] = {
                    "source": src,
                    "target": tgt,
                    "relation": relation,
                    "authority": str(upd.get("authority") or upd.get("authority_status") or "Unknown").strip(),
                    "speaker_pronoun": str(upd.get("speaker_pronoun") or "").strip(),
                    "listener_address": str(upd.get("listener_address") or "").strip(),
                    "polite_particle": str(upd.get("polite_particle") or "").strip(),
                    "speech_note": str(upd.get("speech_note") or reason).strip(),
                    "evidence_cue": ev_cue,
                    "reason": reason,
                }
                if "forbid_informal" in upd:
                    entry_upd["forbid_informal"] = bool(upd.get("forbid_informal"))
                cleaned_updates.append(entry_upd)

    return {
        "episode_summary": summary,
        "glossary": cleaned_glossary,
        "relationships": cleaned_rels,
        "relationship_updates": cleaned_updates,
    }


def run_episode_pipeline(
    *,
    options: PipelineOptions,
    vault: ShowVault,
    client: LLMClient,
    media_hook: Any | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    on_cue_update: Callable[[dict[int, TranslationResult]], None] | None = None,
) -> dict[str, Any]:
    """Execute Pass 0 -> Pass 1 -> Pass 2 -> Export -> Verify for one episode."""
    progress_cb = on_progress or (lambda _done, _total, _msg: None)
    cue_cb = on_cue_update or (lambda _results: None)

    all_cues = parse_subtitles(options.subtitle_path, encoding=options.encoding)
    cues = all_cues[: options.limit] if options.limit else all_cues

    secondary_cues = (
        parse_subtitles(options.secondary_subtitle_path, encoding=options.secondary_encoding)
        if options.secondary_subtitle_path
        else None
    )
    secondary_aligned = align_secondary(cues, secondary_cues) if secondary_cues is not None else None

    # Determine source language (CLI override > ShowProfile > script inference)
    inferred_src = infer_script_language(
        [c.text for c in (secondary_cues if secondary_cues else all_cues)]
    )
    source_lang = normalize_language_code(
        options.source_language or vault.profile.source_language or inferred_src
    )
    if source_lang and not vault.profile.source_language:
        vault.profile.source_language = source_lang
        vault.save_profile()

    target_lang = options.target_language or vault.profile.target_language
    strip_punct = vault.profile.burmese_strip_punctuation
    episode_label = options.episode_label or options.subtitle_path.stem

    # Optional Pass 0 cache key (depends on full subtitle + show profile + prior glossary)
    pass0_sig = {
        "prompt_version": PROMPT_VERSION,
        "subtitle": file_identity(options.subtitle_path),
        "secondary": file_identity(options.secondary_subtitle_path) if options.secondary_subtitle_path else None,
        "target_language": target_lang.casefold(),
        "source_language": source_lang,
        "profile_rules": digest(vault.profile.to_dict()),
        "pass0_model": options.pass0_model or options.model,
    }

    # Pre-Pass-0 cache object to look up cached Pass 0 blueprint independently of
    # characters added by later episodes.
    base_cache_sig = {
        **pass0_sig,
        "cues": digest([c.payload() for c in cues]),
        "model": options.model,
        "track_speakers": options.track_speakers,
        "send_frames": options.send_frames,
        "use_asr": options.use_asr,
    }
    initial_cache_sig = {
        **base_cache_sig,
        "episode_glossary_digest": digest(vault.glossary.relevant_signature_entries(cues, secondary_aligned)),
    }
    cache = TranslationCache(options.cache_path, initial_cache_sig)

    # ------------------------------------------------------------------
    # PASS 0: Full-Episode Glossary & Episode Arc Lock (1 cheap text call)
    # ------------------------------------------------------------------
    blueprint: dict[str, Any] = {"episode_summary": "", "glossary": [], "relationships": []}
    pass0_stats = {"entries_added": 0, "entries_merged": 0, "relationships_added": 0}

    if options.run_pass0:
        cached_bp = None if options.force else cache.get_pass0(pass0_sig)
        if cached_bp is not None:
            blueprint = cached_bp
            LOG.info("Pass 0: reused cached episode blueprint (%d glossary items)", len(blueprint.get("glossary", [])))
        else:
            progress_cb(0, len(cues), "Pass 0: building locked episode glossary & summary")
            pass0_cues = clean_pass0_cues(all_cues)
            pass0_sec = clean_pass0_cues(secondary_cues) if secondary_cues else None
            pass0_msgs = build_pass0_messages(
                pass0_cues,
                vault.profile,
                vault.glossary,
                secondary_cues=pass0_sec,
                source_language=source_lang,
            )
            try:
                blueprint = client.request_json(
                    model=options.pass0_model or options.model,
                    messages=pass0_msgs,
                    request_type="pass0",
                    validator=validate_pass0_payload,
                    max_tokens=8192,
                    temperature=0.1,
                    failure_artifact_path=options.failure_dir / "pass0_failed_response.json",
                )
            except ProviderError as exc:
                LOG.warning("Pass 0 failed (%s); continuing with existing show glossary", exc)
            else:
                pass0_stats = vault.glossary.merge_pass0_blueprint(
                    blueprint,
                    episode_label=episode_label,
                    valid_cue_indices={c.index for c in all_cues},
                )
                vault.save_glossary()
                cache.set_pass0(blueprint, pass0_sig)
                LOG.info(
                    "Pass 0 complete: +%d new glossary entries, %d merged, +%d relationships (total locked: %d)",
                    pass0_stats["entries_added"],
                    pass0_stats["entries_merged"],
                    pass0_stats["relationships_added"],
                    len(vault.glossary.entries),
                )
                for shift in pass0_stats.get("status_shifts") or []:
                    LOG.info(
                        "Status shift detected (cue %d): %s -> %s (%s) — %s",
                        shift["evidence_cue"],
                        shift["source"],
                        shift["target"],
                        shift["relation"],
                        shift["reason"],
                    )

    # Export readable glossary immediately so user can see/review locked spellings
    glossary_export_path = options.output_path.parent / f"glossary_{vault.profile.display_name or vault.profile.series_name}.txt"
    vault.glossary.export_readable(glossary_export_path, episode_label=episode_label)

    if options.pass0_only:
        return {
            "pass0_only": True,
            "episode_summary": blueprint.get("episode_summary", ""),
            "glossary_path": str(vault.glossary_path),
            "glossary_readable_path": str(glossary_export_path),
            "glossary_count": len(vault.glossary.entries),
            "pass0_stats": pass0_stats,
            "usage": client.usage.to_dict(),
        }

    # Re-bind cache signature AFTER Pass 0 locks the episode's relevant spellings.
    # Scoped strictly to entities appearing in THIS episode so later episodes adding
    # brand-new characters never invalidate earlier episodes' caches.
    final_cache_sig = {
        **base_cache_sig,
        "episode_glossary_digest": digest(vault.glossary.relevant_signature_entries(cues, secondary_aligned)),
    }
    if digest(final_cache_sig) != cache.key:
        cache = TranslationCache(options.cache_path, final_cache_sig)
    if options.run_pass0 and blueprint.get("episode_summary") and cache.get_pass0(pass0_sig) is None:
        cache.set_pass0(blueprint, pass0_sig)

    # ------------------------------------------------------------------
    # PASS 1: Scene-Gap Batched Translation with Static Cacheable Prefix
    # ------------------------------------------------------------------
    split_pairs = heuristic_split_pairs(cues)
    batches = build_dialogue_batches(
        cues,
        batch_size=options.batch_size,
        max_seconds=options.max_batch_seconds,
        scene_gap=options.scene_gap,
        forced_pairs=split_pairs,
    )

    # Build an episode-scoped glossary view for worker prompts so a 25-episode show with
    # 100+ characters only sends entities relevant to THIS episode (still 100% static across
    # every batch of this episode for prompt caching, while cutting prompt tokens sharply).
    bp_canonicals = {
        str(item.get("canonical") or "")
        for item in (blueprint.get("glossary") or [])
        if isinstance(item, dict) and item.get("canonical")
    }
    episode_glossary = vault.glossary.episode_subset(all_cues, secondary_aligned, extra_canonicals=bp_canonicals)

    # Static system prompt (identical across EVERY batch -> maximizes prompt caching!)
    system_prompt = build_worker_system_prompt(
        vault.profile,
        episode_glossary,
        episode_summary=blueprint.get("episode_summary", ""),
        source_language=source_lang,
        track_speakers=options.track_speakers,
    )

    results: dict[int, TranslationResult] = {}
    if not options.force:
        for cue in cues:
            cached_item = cache.get(cue)
            if cached_item is not None:
                results[cue.index] = cached_item
    if results:
        cue_cb(dict(results))

    pending_batches = [b for b in batches if not all(c.index in results for c in b)]
    positions = {cue.index: pos for pos, cue in enumerate(cues)}

    LOG.info(
        "Pass 1: %d cues grouped into %d scene-gap batches (avg %.1f cues/batch); %d cues cached, %d batches to translate",
        len(cues),
        len(batches),
        len(cues) / max(1, len(batches)),
        len(results),
        len(pending_batches),
    )
    progress_cb(len(results), len(cues), f"Pass 1: translating {len(pending_batches)} batch(es)")

    def _translate_one_batch(
        batch: list[Cue],
        prior_ctx: list[dict[str, Any]],
        next_ctx: list[dict[str, Any]],
        asr_map: dict[int, str] | None,
        frame_images: list[dict[str, Any]] | None,
    ) -> tuple[list[Cue], list[TranslationResult]]:
        # Scoped source register evidence (only tags that actually matched!)
        reg_map: dict[int, list[str]] = {}
        for cue in batch:
            tags: list[str] = []
            if secondary_aligned and secondary_aligned.get(cue.index):
                for sec_txt in secondary_aligned[cue.index]:
                    tags.extend(detect_source_register(sec_txt, source_lang))
            elif source_lang in {"ko", "zh", "yue", "th", "ja"}:
                tags.extend(detect_source_register(cue.text, source_lang))
            if asr_map and asr_map.get(cue.index):
                tags.extend(detect_source_register(asr_map[cue.index], source_lang))
            if tags:
                reg_map[cue.index] = list(dict.fromkeys(tags))

        reminders = vault.glossary.batch_reminders(batch, secondary_aligned)
        user_content = build_worker_user_content(
            batch,
            prior_context=prior_ctx,
            next_context=next_ctx,
            secondary=secondary_aligned,
            batch_reminders=reminders,
            register_tags=reg_map,
            asr_map=asr_map,
            frame_images=frame_images,
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        translated = client.request_json(
            model=options.model,
            messages=messages,
            request_type="worker",
            validator=lambda data: validate_translation_response(data, batch, target_lang, strip_punct),
            temperature=options.temperature,
            failure_artifact_path=options.failure_dir / f"worker_failed_{batch[0].index}_{batch[-1].index}.json",
        )
        return batch, translated

    effective_concurrency = max(1, min(options.concurrency, client.pool.size, max(1, len(pending_batches))))

    def _checkpoint(completed_futures: set[Any], in_flight: dict[Any, list[Cue]]) -> None:
        errors: list[BaseException] = []
        for fut in completed_futures:
            in_flight.pop(fut, None)
            try:
                done_batch, done_results = fut.result()
            except BaseException as exc:
                errors.append(exc)
                continue
            cache.put_batch(done_batch, done_results)
            for cue, res in zip(done_batch, done_results, strict=True):
                results[cue.index] = res
            export_subtitles(
                cues,
                results,
                options.output_path,
                target_lang,
                formats=options.formats,
                partial=True,
                source_path=options.subtitle_path,
                strip_burmese_punctuation=strip_punct,
            )
            progress_cb(len(results), len(cues), f"Checkpoint {len(results)}/{len(cues)} cues")
            cue_cb(dict(results))
        if errors:
            raise errors[0]

    if pending_batches:
        in_flight: dict[Any, list[Cue]] = {}
        with ThreadPoolExecutor(max_workers=effective_concurrency, thread_name_prefix="subtranslate-worker") as executor:
            try:
                for batch_pos, batch in enumerate(pending_batches):
                    while len(in_flight) >= effective_concurrency:
                        done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                        _checkpoint(done, in_flight)

                    start_pos = positions[batch[0].index]
                    end_pos = positions[batch[-1].index] + 1

                    prior_ctx = [
                        {
                            "i": prev.index,
                            "s": prev.text,
                            "t": results[prev.index].translation,
                        }
                        for prev in cues[max(0, start_pos - options.prior_context_lines) : start_pos]
                        if prev.index in results
                    ]
                    next_ctx = [
                        {"i": nxt.index, "s": nxt.text}
                        for nxt in cues[end_pos : end_pos + options.next_context_lines]
                    ]

                    asr_map = None
                    frame_images = None
                    if media_hook is not None:
                        media_data = media_hook.prepare_batch(batch)
                        asr_map = media_data.get("asr_map")
                        frame_images = media_data.get("frames")

                    fut = executor.submit(_translate_one_batch, batch, prior_ctx, next_ctx, asr_map, frame_images)
                    in_flight[fut] = batch

                    # Warm up the provider's prefix cache on Batch 1 before fanning out
                    # parallel workers, so Batches 2..N hit the cached system prompt.
                    if batch_pos == 0 and effective_concurrency > 1 and len(pending_batches) > 1:
                        done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                        _checkpoint(done, in_flight)

                while in_flight:
                    done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                    _checkpoint(done, in_flight)
            except BaseException:
                client.pool.cancel()
                for fut in in_flight:
                    fut.cancel()
                raise

    # ------------------------------------------------------------------
    # PASS 2: Deterministic Normalization + Surgical Consistency Repair
    # ------------------------------------------------------------------
    normalized_indices = vault.glossary.normalize_never_use(results)
    if normalized_indices:
        LOG.info("Pass 2: deterministically normalized forbidden variants in %d cue(s)", len(normalized_indices))
        for idx in normalized_indices:
            cue = cues[positions[idx]]
            cache.put_single(cue, results[idx])

    violations = vault.glossary.audit_consistency(cues, results, secondary_aligned, language=target_lang)
    repaired_count = 0

    if violations and options.run_repair:
        progress_cb(len(results), len(cues), f"Pass 2: surgically repairing {len(violations)} drifted cue(s)")
        target_violations = violations[: options.max_repair_cues]
        for start in range(0, len(target_violations), 25):
            chunk = target_violations[start : start + 25]
            chunk_cues = [cues[positions[v["index"]]] for v in chunk]
            repair_msgs = build_repair_messages(chunk, vault.profile, vault.glossary)
            try:
                fixed_results = client.request_json(
                    model=options.model,
                    messages=repair_msgs,
                    request_type="repair",
                    validator=lambda data, cc=chunk_cues: validate_translation_response(data, cc, target_lang, strip_punct),
                    temperature=0.1,
                    failure_artifact_path=options.failure_dir / f"repair_failed_{chunk[0]['index']}.json",
                )
            except ProviderError as exc:
                LOG.warning("Pass 2 surgical repair skipped after error: %s", exc)
                break
            else:
                for cue, fixed in zip(chunk_cues, fixed_results, strict=True):
                    if fixed.translation != results[cue.index].translation:
                        fixed.speaker = fixed.speaker or results[cue.index].speaker
                        fixed.listener = fixed.listener or results[cue.index].listener
                        if "consistency_repaired" not in fixed.quality_flags:
                            fixed.quality_flags.append("consistency_repaired")
                        results[cue.index] = fixed
                        cache.put_single(cue, fixed)
                        repaired_count += 1
        # Re-audit after surgical repair
        violations = vault.glossary.audit_consistency(cues, results, secondary_aligned, language=target_lang)

    # ------------------------------------------------------------------
    # FINAL EXPORT & STRUCTURAL VERIFICATION
    # ------------------------------------------------------------------
    cue_cb(dict(results))
    written_outputs = export_subtitles(
        cues,
        results,
        options.output_path,
        target_lang,
        formats=options.formats,
        partial=False,
        source_path=options.subtitle_path,
        strip_burmese_punctuation=strip_punct,
    )

    # Remove temporary .partial.* files after verified final export
    for fmt in (*options.formats, "json"):
        partial_candidate = options.output_path.with_name(options.output_path.stem + ".partial." + fmt)
        partial_candidate.unlink(missing_ok=True)

    verification = None
    srt_out = next((p for p in written_outputs if p.suffix.lower() == ".srt"), None)
    if srt_out is not None and options.subtitle_path.suffix.lower() == ".srt":
        verification = verify_subtitles(
            options.subtitle_path,
            srt_out,
            language=target_lang,
            limit=options.limit,
            strip_burmese_punctuation=strip_punct,
        )
        if not verification["structurally_valid"]:
            raise RuntimeError(f"Final SRT verification failed: {verification['errors']}")

    usage_dict = client.usage.to_dict()
    est_cost = client.usage.estimated_cost_usd(
        options.input_price_per_m,
        options.cached_input_price_per_m,
        options.output_price_per_m,
    )
    if est_cost is not None:
        usage_dict["estimated_cost_usd"] = round(est_cost, 6)

    cache.mark_complete(written_outputs, usage_dict)
    vault.glossary.export_readable(glossary_export_path, episode_label=episode_label)

    return {
        "outputs": [str(p) for p in written_outputs],
        "glossary_path": str(vault.glossary_path),
        "glossary_readable_path": str(glossary_export_path),
        "total_cues": len(cues),
        "batches_count": len(batches),
        "normalized_cues": len(normalized_indices),
        "repaired_cues": repaired_count,
        "remaining_glossary_warnings": len(violations),
        "verification": verification,
        "usage": usage_dict,
    }
