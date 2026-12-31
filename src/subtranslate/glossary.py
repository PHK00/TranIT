"""Unified cross-episode glossary engine for 100% consistent names, places, titles, terms, and pronouns."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .language_rules import get_target_pronoun_pack, is_generic_kinship_or_title
from .models import Cue, GlossaryEntry, RelationshipEntry, TranslationResult
from .subtitles import atomic_json, atomic_text

LATIN_ONLY_RE = re.compile(r"^[A-Za-z0-9\s'’.\-]+$")
COMMON_SHORT_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "for", "from",
    "go", "had", "has", "have", "he", "her", "him", "his", "how", "i", "if", "in", "is",
    "it", "me", "my", "no", "not", "now", "of", "oh", "ok", "on", "one", "or", "our",
    "she", "so", "the", "to", "us", "was", "we", "who", "why", "yes", "you", "your",
}


def fold_name_key(value: str) -> str:
    """Normalize a name for fuzzy alias deduplication across scripts."""
    raw = (value or "").strip()
    if not raw:
        return ""
    if LATIN_ONLY_RE.match(raw):
        alnum = re.sub(r"[^A-Za-z0-9]+", "", raw).casefold()
        # Collapse repeated letters (e.g. Yuujin/Yujin) without ever collapsing digits (e.g. 001 vs 011).
        return re.sub(r"([a-z])\1+", r"\1", alnum)
    return re.sub(r"[\s\-_'’\"·•.,!?()\[\]{}]+", "", raw).casefold()


def alias_matches_text(alias: str, text: str) -> bool:
    """Multilingual matcher supporting Latin word-boundaries and CJK/Korean/Thai substrings."""
    alias = (alias or "").strip()
    text = text or ""
    if not alias or not text:
        return False

    if LATIN_ONLY_RE.match(alias):
        if len(alias) < 2 or alias.casefold() in COMMON_SHORT_STOPWORDS:
            return False
        tokens = [re.escape(part) for part in re.split(r"[\s\-]+", alias) if part]
        if not tokens:
            return False
        pattern = r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(tokens) + r"(?![A-Za-z0-9])"
        return re.search(pattern, text, re.IGNORECASE) is not None

    if len(alias) < 2:
        return False
    if alias in text:
        return True
    compact_alias = re.sub(r"\s+", "", alias)
    if len(compact_alias) >= 2 and compact_alias in re.sub(r"\s+", "", text):
        return True
    return False


def target_present_in_translation(target: str, translation: str) -> bool:
    """Check whether the locked target spelling appears in the translated text."""
    target = (target or "").strip()
    translation = translation or ""
    if not target or not translation:
        return False
    if LATIN_ONLY_RE.match(target):
        tokens = [re.escape(part) for part in re.split(r"[\s\-]+", target) if part]
        pattern = r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(tokens) + r"(?![A-Za-z0-9])"
        return re.search(pattern, translation, re.IGNORECASE) is not None
    return target in translation


class ShowGlossary:
    """Persistent, editable per-show glossary & pronoun table shared across all episodes."""

    VERSION = 1

    def __init__(
        self,
        path: Path | str | None = None,
        series_name: str = "",
        name_style: str = "transliterate",
        entries: list[GlossaryEntry] | None = None,
        relationships: list[RelationshipEntry] | None = None,
    ):
        self.path = Path(path) if path is not None else None
        self.series_name = series_name
        self.name_style = name_style
        self.entries: list[GlossaryEntry] = list(entries or [])
        self.relationships: list[RelationshipEntry] = list(relationships or [])

    @classmethod
    def load(cls, path: Path | str, series_name: str = "", name_style: str = "transliterate") -> ShowGlossary:
        p = Path(path)
        if not p.exists():
            return cls(path=p, series_name=series_name, name_style=name_style)
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid glossary JSON in {p}")
        entries = [GlossaryEntry.from_dict(item) for item in (raw.get("entries") or [])]
        relationships = [RelationshipEntry.from_dict(item) for item in (raw.get("relationships") or [])]
        return cls(
            path=p,
            series_name=str(raw.get("series_name") or series_name),
            name_style=str(raw.get("name_style") or name_style),
            entries=entries,
            relationships=relationships,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.VERSION,
            "series_name": self.series_name,
            "name_style": self.name_style,
            "entries": [entry.to_dict() for entry in self.entries],
            "relationships": [rel.to_dict() for rel in self.relationships],
        }

    def save(self, path: Path | str | None = None) -> Path:
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError("No path configured for ShowGlossary.save()")
        self.path = target
        atomic_json(target, self.to_dict())
        return target

    def find_matching_entry(self, canonical: str, aliases: list[str] | None = None) -> GlossaryEntry | None:
        """Locate an existing glossary entry sharing a canonical name, target, or folded alias."""
        probe_keys = {fold_name_key(v) for v in [canonical, *(aliases or [])] if fold_name_key(v)}
        if not probe_keys:
            return None
        for entry in self.entries:
            entry_keys = {
                fold_name_key(v)
                for v in [*entry.all_source_forms(), entry.target]
                if fold_name_key(v)
            }
            if probe_keys & entry_keys:
                return entry
        return None

    def find_relationship(self, speaker: str, listener: str) -> RelationshipEntry | None:
        """Resolve directional relationship for (speaker -> listener), falling back to inverse authority."""
        if not speaker or not listener:
            return None
        spk_entry = self.find_matching_entry(speaker)
        lst_entry = self.find_matching_entry(listener)
        spk_key = fold_name_key(spk_entry.canonical if spk_entry else speaker)
        lst_key = fold_name_key(lst_entry.canonical if lst_entry else listener)
        if not spk_key or not lst_key or spk_key == lst_key:
            return None

        # 1. Exact directional match
        for rel in self.relationships:
            r_src = self.find_matching_entry(rel.source)
            r_tgt = self.find_matching_entry(rel.target)
            if (
                fold_name_key(r_src.canonical if r_src else rel.source) == spk_key
                and fold_name_key(r_tgt.canonical if r_tgt else rel.target) == lst_key
            ):
                return rel

        # 2. Inverse fallback when only (listener -> speaker) is recorded
        inverse_auth = {"Superior": "Subordinate", "Subordinate": "Superior", "Equal": "Equal", "Unknown": "Unknown"}
        for rel in self.relationships:
            r_src = self.find_matching_entry(rel.source)
            r_tgt = self.find_matching_entry(rel.target)
            if (
                fold_name_key(r_src.canonical if r_src else rel.source) == lst_key
                and fold_name_key(r_tgt.canonical if r_tgt else rel.target) == spk_key
            ):
                auth = inverse_auth.get(rel.authority, "Unknown")
                return RelationshipEntry(
                    source=spk_entry.canonical if spk_entry else speaker,
                    target=lst_entry.canonical if lst_entry else listener,
                    relation=f"inverse of {rel.relation}",
                    authority=auth,
                    forbid_informal=(auth == "Subordinate"),
                    locked=False,
                )
        return None

    def upsert_entry(
        self,
        incoming: GlossaryEntry,
        *,
        overwrite_locked: bool = False,
        episode_label: str = "",
    ) -> tuple[GlossaryEntry, str]:
        """Merge a glossary entry, protecting locked spellings and pronouns from Pass 0 drift."""
        existing = self.find_matching_entry(incoming.canonical, incoming.aliases)
        if existing is None:
            if episode_label and not incoming.first_episode:
                incoming.first_episode = episode_label
            self.entries.append(incoming)
            return incoming, "added"

        existing_folded = {fold_name_key(v) for v in existing.all_source_forms()}
        for candidate in incoming.all_source_forms():
            if existing.category == "character" and is_generic_kinship_or_title(candidate):
                continue
            if candidate != existing.canonical and candidate not in existing.aliases:
                if fold_name_key(candidate) not in existing_folded or candidate not in existing.aliases:
                    existing.aliases.append(candidate)

        if not existing.notes and incoming.notes:
            existing.notes = incoming.notes

        # Fill missing character pronoun metadata, or update when overwrite_locked=True
        if existing.category == "character":
            if overwrite_locked:
                if incoming.gender:
                    existing.gender = incoming.gender
                if incoming.self_pronoun:
                    existing.self_pronoun = incoming.self_pronoun
                if incoming.polite_particle:
                    existing.polite_particle = incoming.polite_particle
            else:
                if not existing.gender and incoming.gender:
                    existing.gender = incoming.gender
                if not existing.self_pronoun and incoming.self_pronoun:
                    existing.self_pronoun = incoming.self_pronoun
                if not existing.polite_particle and incoming.polite_particle:
                    existing.polite_particle = incoming.polite_particle

        for bad in incoming.never_use:
            if bad and bad != existing.target and bad not in existing.never_use:
                existing.never_use.append(bad)

        if existing.locked and not overwrite_locked:
            if incoming.target and incoming.target != existing.target:
                if incoming.target not in existing.never_use:
                    existing.never_use.append(incoming.target)
            return existing, "merged"

        old_target = existing.target
        if incoming.target and incoming.target != old_target:
            existing.target = incoming.target
            if old_target and old_target not in existing.never_use:
                existing.never_use.append(old_target)
        existing.locked = incoming.locked
        if incoming.category:
            existing.category = incoming.category
        return existing, "updated"

    def upsert_relationship(
        self,
        incoming: RelationshipEntry,
        *,
        overwrite_locked: bool = False,
    ) -> bool:
        """Add or enrich a directional relationship, protecting locked pair pronouns."""
        src_key = fold_name_key(incoming.source)
        tgt_key = fold_name_key(incoming.target)
        for existing in self.relationships:
            if fold_name_key(existing.source) == src_key and fold_name_key(existing.target) == tgt_key:
                if overwrite_locked or not existing.locked:
                    if incoming.relation:
                        existing.relation = incoming.relation
                    if incoming.authority != "Unknown":
                        existing.authority = incoming.authority
                    if incoming.speaker_pronoun:
                        existing.speaker_pronoun = incoming.speaker_pronoun
                    if incoming.listener_address:
                        existing.listener_address = incoming.listener_address
                    if incoming.polite_particle:
                        existing.polite_particle = incoming.polite_particle
                    existing.forbid_informal = incoming.forbid_informal
                    if incoming.speech_note:
                        existing.speech_note = incoming.speech_note
                    existing.locked = incoming.locked
                else:
                    # Protected: only fill fields that were previously empty
                    if existing.authority == "Unknown" and incoming.authority != "Unknown":
                        existing.authority = incoming.authority
                        if existing.authority == "Subordinate":
                            existing.forbid_informal = True
                    if not existing.speaker_pronoun and incoming.speaker_pronoun:
                        existing.speaker_pronoun = incoming.speaker_pronoun
                    if not existing.listener_address and incoming.listener_address:
                        existing.listener_address = incoming.listener_address
                    if not existing.polite_particle and incoming.polite_particle:
                        existing.polite_particle = incoming.polite_particle
                    if not existing.speech_note and incoming.speech_note:
                        existing.speech_note = incoming.speech_note
                return False
        self.relationships.append(incoming)
        return True

    def merge_pass0_blueprint(
        self,
        blueprint: dict[str, Any],
        episode_label: str = "",
        valid_cue_indices: set[int] | None = None,
    ) -> dict[str, Any]:
        """Merge Pass 0 glossary & pronoun discoveries, plus evidence-backed plot status shifts."""
        added = 0
        merged = 0
        rels_added = 0
        status_shifts: list[dict[str, Any]] = []

        for item in blueprint.get("glossary") or []:
            if not isinstance(item, dict):
                continue
            try:
                entry = GlossaryEntry.from_dict({**item, "locked": True})
            except ValueError:
                continue
            _, action = self.upsert_entry(entry, overwrite_locked=False, episode_label=episode_label)
            if action == "added":
                added += 1
            else:
                merged += 1

        for item in blueprint.get("relationships") or []:
            if not isinstance(item, dict):
                continue
            try:
                rel = RelationshipEntry.from_dict({**item, "locked": True})
            except ValueError:
                continue
            if self.upsert_relationship(rel, overwrite_locked=False):
                rels_added += 1

        # Explicit mid-series plot milestones (e.g., coronation, marriage, confession)
        # require BOTH a reason AND an integer evidence_cue present in this episode.
        for item in blueprint.get("relationship_updates") or []:
            if not isinstance(item, dict):
                continue
            reason = str(item.get("reason") or "").strip()
            ev_cue = item.get("evidence_cue")
            if not reason or isinstance(ev_cue, bool) or not isinstance(ev_cue, int):
                continue
            if valid_cue_indices is not None and ev_cue not in valid_cue_indices:
                continue
            try:
                updated_rel = RelationshipEntry.from_dict({**item, "locked": True})
            except ValueError:
                continue
            self.upsert_relationship(updated_rel, overwrite_locked=True)
            status_shifts.append(
                {
                    "source": updated_rel.source,
                    "target": updated_rel.target,
                    "relation": updated_rel.relation,
                    "authority": updated_rel.authority,
                    "speaker_pronoun": updated_rel.speaker_pronoun,
                    "listener_address": updated_rel.listener_address,
                    "evidence_cue": ev_cue,
                    "reason": reason,
                }
            )

        return {
            "entries_added": added,
            "entries_merged": merged,
            "relationships_added": rels_added,
            "status_shifts": status_shifts,
        }

    def episode_subset(
        self,
        cues: list[Cue],
        secondary: dict[int, list[str]] | None = None,
        extra_canonicals: set[str] | None = None,
    ) -> ShowGlossary:
        """Return a read-only view containing only entries & relationships relevant to THIS episode.

        The full show database stays intact in ``shows/<series>/glossary.json``; this view
        prevents a 130-character 25-episode series from paying prompt tokens on every batch
        for characters that never appear in the current episode.
        """
        cue_hits = self.match_cues(cues, secondary)
        matched_keys: set[str] = set()
        for pairs in cue_hits.values():
            for entry, _matched in pairs:
                matched_keys.add(fold_name_key(entry.canonical))
        for extra in extra_canonicals or ():
            k = fold_name_key(extra)
            if k:
                matched_keys.add(k)

        if not matched_keys:
            return self

        kept_entries = [
            e for e in self.entries if fold_name_key(e.canonical) in matched_keys
        ]
        # Keep relationships where at least one endpoint appears in this episode (or both)
        kept_rels = [
            r
            for r in self.relationships
            if fold_name_key(r.source) in matched_keys and fold_name_key(r.target) in matched_keys
        ]
        if not kept_rels:
            kept_rels = [
                r
                for r in self.relationships
                if fold_name_key(r.source) in matched_keys or fold_name_key(r.target) in matched_keys
            ]
        return ShowGlossary(
            path=self.path,
            series_name=self.series_name,
            name_style=self.name_style,
            entries=kept_entries,
            relationships=kept_rels,
        )

    def render_for_prompt(self, max_entries: int = 120, compact: bool = True) -> str:
        """Render a compact, cache-friendly glossary + locked pronoun table for the static system prefix.

        When ``compact=True`` (default for workers), trims verbose prose notes and redundant
        alias lists (already matched locally into per-batch ``must_use`` reminders) to cut
        worker input tokens by ~50-60% without sacrificing consistency.
        """
        if not self.entries and not self.relationships:
            return ""
        lines: list[str] = []
        if self.entries:
            lines.append("LOCKED GLOSSARY (exact target after '=>'):")
            for entry in self.entries[:max_entries]:
                alias_limit = 3 if compact else 8
                alias_part = f" ({', '.join(entry.aliases[:alias_limit])})" if entry.aliases else ""
                meta_tags = [entry.category[:4] if compact and entry.category == "character" else entry.category]
                if entry.gender and entry.gender != "unknown":
                    meta_tags.append("M" if (compact and entry.gender == "male") else "F" if (compact and entry.gender == "female") else entry.gender)
                if entry.self_pronoun:
                    meta_tags.append(f"self={entry.self_pronoun}")
                if entry.polite_particle:
                    meta_tags.append(f"p={entry.polite_particle}" if compact else f"particle={entry.polite_particle}")
                note_text = entry.notes
                if compact and len(note_text) > 55:
                    note_text = note_text[:52].rstrip() + "..."
                note_part = f" — {note_text}" if note_text else ""
                avoid_part = f" [NO:{','.join(entry.never_use[:3])}]" if entry.never_use else ""
                lines.append(
                    f"- {entry.canonical}{alias_part} => {entry.target} [{','.join(meta_tags)}]{note_part}{avoid_part}"
                )
        if self.relationships:
            lines.append("")
            lines.append(
                "LOCKED CHARACTER RELATIONSHIPS & PRONOUNS (source -> target; use these EXACT single forms without alternating synonyms):"
            )
            for rel in self.relationships[:60]:
                pron_bits: list[str] = []
                if rel.speaker_pronoun:
                    pron_bits.append(f'self="{rel.speaker_pronoun}"')
                if rel.listener_address:
                    pron_bits.append(f'address="{rel.listener_address}"')
                if rel.polite_particle:
                    pron_bits.append(f'particle="{rel.polite_particle}"')
                if rel.forbid_informal:
                    if rel.forbidden_pronouns:
                        pron_bits.append("FORBID " + "/".join(rel.forbidden_pronouns))
                    else:
                        pron_bits.append("FORBID informal pronouns")
                pron_part = (" | " + ", ".join(pron_bits)) if pron_bits else ""
                note_text = rel.speech_note
                if compact and len(note_text) > 48:
                    note_text = note_text[:45].rstrip() + "..."
                note = f" ({note_text})" if (note_text and not (compact and pron_bits)) else ""
                lines.append(f"- {rel.source} -> {rel.target}: {rel.relation} [{rel.authority}]{pron_part}{note}")
        return "\n".join(lines)

    def match_cues(
        self,
        cues: list[Cue],
        secondary: dict[int, list[str]] | None = None,
    ) -> dict[int, list[tuple[GlossaryEntry, str]]]:
        """Find every glossary entry mentioned in each cue (primary or secondary, any script)."""
        hits: dict[int, list[tuple[GlossaryEntry, str]]] = {}
        indexed_entries = sorted(
            self.entries,
            key=lambda e: (-max((len(f) for f in e.all_source_forms()), default=0), e.canonical),
        )
        for cue in cues:
            texts = [cue.text]
            if secondary and cue.index in secondary:
                texts.extend(secondary[cue.index])
            combined = "\n".join(texts)
            cue_matches: list[tuple[GlossaryEntry, str]] = []
            seen_canonicals: set[str] = set()
            for entry in indexed_entries:
                if entry.canonical in seen_canonicals:
                    continue
                matched_alias = next(
                    (
                        form
                        for form in sorted(entry.all_source_forms(), key=len, reverse=True)
                        if alias_matches_text(form, combined)
                    ),
                    None,
                )
                if matched_alias is not None:
                    seen_canonicals.add(entry.canonical)
                    cue_matches.append((entry, matched_alias))
            if cue_matches:
                hits[cue.index] = cue_matches
        return hits

    def relevant_signature_entries(
        self,
        cues: list[Cue],
        secondary: dict[int, list[str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Return a stable cache-signature subset of entity spellings used in these cues.

        Scoped strictly to canonical/target spellings of entities present in THIS episode so
        later episodes adding new characters or newly discovered relationships never falsely
        invalidate earlier episodes' caches. Use ``--force`` to re-translate after manual
        relationship/style tweaks.
        """
        cue_hits = self.match_cues(cues, secondary)
        seen: dict[str, GlossaryEntry] = {}
        for pairs in cue_hits.values():
            for entry, _matched in pairs:
                seen[entry.canonical] = entry
        return [
            {
                "canonical": entry.canonical,
                "target": entry.target,
            }
            for _key, entry in sorted(seen.items(), key=lambda kv: kv[0].casefold())
        ]

    def batch_reminders(
        self,
        cues: list[Cue],
        secondary: dict[int, list[str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Build ultra-compact per-batch glossary reminders for entities actually appearing in this batch."""
        cue_hits = self.match_cues(cues, secondary)
        seen: dict[str, dict[str, Any]] = {}
        for cue_idx, pairs in cue_hits.items():
            for entry, _matched in pairs:
                row = seen.get(entry.canonical)
                if row is None:
                    row = {"s": entry.canonical, "t": entry.target, "cues": []}
                    if entry.never_use:
                        row["no"] = entry.never_use[:4]
                    seen[entry.canonical] = row
                row["cues"].append(cue_idx)
        return list(seen.values())

    def normalize_never_use(self, results: dict[int, TranslationResult]) -> list[int]:
        """Deterministically replace unambiguous forbidden variant spellings with the locked target."""
        if not self.entries:
            return []
        target_owners: dict[str, set[str]] = {}
        for entry in self.entries:
            target_owners.setdefault(entry.target, set()).add(entry.canonical)

        changed_indices: set[int] = set()
        for entry_idx, entry in enumerate(self.entries):
            if not entry.never_use:
                continue
            safe_replacements = [
                bad
                for bad in sorted(entry.never_use, key=len, reverse=True)
                if bad and bad != entry.target and target_owners.get(bad, set()) <= {entry.canonical}
            ]
            if not safe_replacements:
                continue
            sentinel = f"\x00GLOSS{entry_idx}\x00"
            for cue_idx, result in results.items():
                original = result.translation
                if not original:
                    continue
                updated = original.replace(entry.target, sentinel) if entry.target in original else original
                for bad in safe_replacements:
                    if LATIN_ONLY_RE.match(bad):
                        tokens = [re.escape(p) for p in re.split(r"[\s\-]+", bad) if p]
                        pat = r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(tokens) + r"(?![A-Za-z0-9])"
                        updated = re.sub(pat, entry.target, updated, flags=re.IGNORECASE)
                    else:
                        updated = updated.replace(bad, entry.target)
                if sentinel in updated:
                    updated = updated.replace(sentinel, entry.target)
                if updated != original:
                    result.translation = updated
                    if "glossary_normalized" not in result.quality_flags:
                        result.quality_flags.append("glossary_normalized")
                    changed_indices.add(cue_idx)
        return sorted(changed_indices)

    def audit_pronouns(
        self,
        cues: list[Cue],
        results: dict[int, TranslationResult],
        language: str = "Burmese",
    ) -> list[dict[str, Any]]:
        """Audit target-language gender pronouns, subordinate informal bans, and locked pair address drift.

        Uses the target language's pronoun pack (Burmese, Thai, Japanese, Korean, Spanish, French,
        German, etc.) when available, plus any explicit per-pair ``forbidden_pronouns`` for any language.
        """
        pack = get_target_pronoun_pack(language) or {}
        male_only_re = pack.get("male_only_re")
        female_only_re = pack.get("female_only_re")
        informal_re = pack.get("informal_re")
        synonym_groups = pack.get("address_synonym_groups") or ()
        self_groups = pack.get("self_pronoun_groups") or ()
        self_patterns = pack.get("self_pronoun_patterns") or {}

        violations: list[dict[str, Any]] = []
        for cue in cues:
            result = results.get(cue.index)
            if result is None or not result.translation:
                continue
            text = re.sub(r"<[^>]+>", "", result.translation)
            issues: list[dict[str, Any]] = []

            spk_entry = self.find_matching_entry(result.speaker) if result.speaker else None
            if spk_entry is not None and spk_entry.category == "character":
                if spk_entry.gender == "male" and female_only_re is not None and female_only_re.search(text):
                    issues.append(
                        {
                            "kind": "gender_pronoun_mismatch",
                            "speaker": spk_entry.canonical,
                            "expected_gender": "male",
                            "required_self_pronoun": spk_entry.self_pronoun or pack.get("default_male_self", ""),
                            "required_polite_particle": spk_entry.polite_particle or pack.get("default_male_particle", ""),
                        }
                    )
                elif spk_entry.gender == "female" and male_only_re is not None and male_only_re.search(text):
                    issues.append(
                        {
                            "kind": "gender_pronoun_mismatch",
                            "speaker": spk_entry.canonical,
                            "expected_gender": "female",
                            "required_self_pronoun": spk_entry.self_pronoun or pack.get("default_female_self", ""),
                            "required_polite_particle": spk_entry.polite_particle or pack.get("default_female_particle", ""),
                        }
                    )

            rel = self.find_relationship(result.speaker, result.listener) if (result.speaker and result.listener) else None
            if rel is not None:
                allowed = [w for w in (rel.speaker_pronoun, rel.listener_address) if w]
                scrubbed = text
                for w in sorted(allowed, key=len, reverse=True):
                    scrubbed = scrubbed.replace(w, "")

                # 1. Explicit per-pair forbidden pronouns (works for ANY target language!)
                explicit_hits = [
                    bad for bad in rel.forbidden_pronouns
                    if bad and alias_matches_text(bad, scrubbed)
                ]
                pack_informal_hit = bool(rel.forbid_informal and informal_re is not None and informal_re.search(scrubbed))
                if explicit_hits or pack_informal_hit:
                    issues.append(
                        {
                            "kind": "informal_pronoun_in_subordinate_speech",
                            "pair": f"{rel.source} -> {rel.target}",
                            "relation": rel.relation,
                            "required_speaker_pronoun": rel.speaker_pronoun or (spk_entry.self_pronoun if spk_entry else ""),
                            "required_listener_address": rel.listener_address,
                            "required_polite_particle": rel.polite_particle,
                        }
                    )

                # 2. Address synonym drift check (e.g. locked နောင်တော် drifted to အစ်ကိုတော် / အစ်ကို)
                if rel.listener_address and synonym_groups:
                    for group in synonym_groups:
                        if rel.listener_address in group and rel.listener_address not in text:
                            drifted = [
                                alt
                                for alt in group
                                if alt != rel.listener_address
                                and re.search(
                                    r"(?<![\u1000-\u109f])" + re.escape(alt) + r"(?:က|ကို|ရဲ့|တို့|လည်း|ပဲ|ဟာ|မှာ|နဲ့)?(?![\u1000-\u109f])",
                                    text,
                                )
                            ]
                            if drifted:
                                issues.append(
                                    {
                                        "kind": "listener_address_drift",
                                        "pair": f"{rel.source} -> {rel.target}",
                                        "found_address": drifted[0],
                                        "required_listener_address": rel.listener_address,
                                    }
                                )
                                break

                # 3. Self-pronoun drift check (e.g. locked ငါ drifted to ကျုပ်, or 僕 drifted to 俺)
                expected_self = rel.speaker_pronoun or (spk_entry.self_pronoun if spk_entry else "")
                if expected_self and self_groups and self_patterns:
                    # Only enforce when the expected form belongs to a known singular self-pronoun group
                    expected_pat = self_patterns.get(expected_self)
                    has_expected = bool(expected_pat and expected_pat.search(text))
                    if not has_expected:
                        for group in self_groups:
                            if expected_self not in group:
                                continue
                            drifted_self = next(
                                (
                                    alt
                                    for alt in group
                                    if alt != expected_self
                                    and alt in self_patterns
                                    and self_patterns[alt].search(text)
                                ),
                                None,
                            )
                            if drifted_self is not None:
                                issues.append(
                                    {
                                        "kind": "self_pronoun_drift",
                                        "pair": f"{rel.source} -> {rel.target}",
                                        "found_self_pronoun": drifted_self,
                                        "required_self_pronoun": expected_self,
                                    }
                                )
                                break

            if issues:
                violations.append(
                    {
                        "index": cue.index,
                        "source": cue.text,
                        "translation": result.translation,
                        "issues": issues,
                    }
                )
        return violations

    def audit_consistency(
        self,
        cues: list[Cue],
        results: dict[int, TranslationResult],
        secondary: dict[int, list[str]] | None = None,
        language: str = "Burmese",
    ) -> list[dict[str, Any]]:
        """Return cues where locked glossary spellings or Burmese pronoun/hierarchy policies drifted."""
        cue_hits = self.match_cues(cues, secondary)
        pronoun_by_idx = {v["index"]: v["issues"] for v in self.audit_pronouns(cues, results, language=language)}
        violations: list[dict[str, Any]] = []
        for cue in cues:
            result = results.get(cue.index)
            if result is None:
                continue
            issues: list[dict[str, Any]] = list(pronoun_by_idx.get(cue.index, []))
            for entry in self.entries:
                for bad in entry.never_use:
                    if bad and target_present_in_translation(bad, result.translation) and not target_present_in_translation(entry.target, result.translation):
                        issues.append(
                            {
                                "kind": "forbidden_variant",
                                "canonical": entry.canonical,
                                "found_variant": bad,
                                "required_target": entry.target,
                            }
                        )
            for entry, matched_alias in cue_hits.get(cue.index, []):
                if not entry.locked:
                    continue
                if not target_present_in_translation(entry.target, result.translation):
                    issues.append(
                        {
                            "kind": "missing_locked_spelling",
                            "canonical": entry.canonical,
                            "matched_source": matched_alias,
                            "required_target": entry.target,
                        }
                    )
            if issues:
                violations.append(
                    {
                        "index": cue.index,
                        "source": cue.text,
                        "translation": result.translation,
                        "issues": issues,
                    }
                )
        return violations

    def export_readable(self, path: Path | str, episode_label: str = "") -> Path:
        """Write a clean, human-readable glossary & pronoun sheet alongside exported subtitles."""
        lines = [
            f"# Show Glossary — {self.series_name}",
            f"# name_style={self.name_style} | entries={len(self.entries)} | relationships={len(self.relationships)}",
        ]
        if episode_label:
            lines.append(f"# updated_after={episode_label}")
        lines.append("")
        for entry in sorted(self.entries, key=lambda e: (e.category, e.canonical.casefold())):
            parts = [
                f"{entry.canonical} => {entry.target}",
                f"category={entry.category}",
                f"locked={'yes' if entry.locked else 'no'}",
            ]
            if entry.gender:
                parts.append(f"gender={entry.gender}")
            if entry.self_pronoun:
                parts.append(f"self={entry.self_pronoun}")
            if entry.polite_particle:
                parts.append(f"particle={entry.polite_particle}")
            if entry.aliases:
                parts.append("aliases=" + ", ".join(entry.aliases))
            if entry.never_use:
                parts.append("never_use=" + ", ".join(entry.never_use))
            if entry.notes:
                parts.append("notes=" + entry.notes)
            lines.append(" | ".join(parts))
        if self.relationships:
            lines.append("")
            lines.append("# Relationships & Locked Pronouns")
            for rel in self.relationships:
                rparts = [f"{rel.source} -> {rel.target}", rel.relation, rel.authority]
                if rel.speaker_pronoun:
                    rparts.append(f"self={rel.speaker_pronoun}")
                if rel.listener_address:
                    rparts.append(f"address={rel.listener_address}")
                if rel.polite_particle:
                    rparts.append(f"particle={rel.polite_particle}")
                if rel.forbid_informal:
                    rparts.append("forbid_informal=yes")
                if rel.speech_note:
                    rparts.append(f"note={rel.speech_note}")
                lines.append(" | ".join(rparts))
        out = Path(path)
        atomic_text(out, "\n".join(lines) + "\n")
        return out
