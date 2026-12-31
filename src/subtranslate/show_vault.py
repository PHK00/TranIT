"""Persistent per-show vault (profile.json + glossary.json) and legacy show migration."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .config import slugify
from .glossary import ShowGlossary
from .models import GlossaryEntry, RelationshipEntry, ShowProfile
from .subtitles import atomic_json


class ShowVault:
    """Manages persistent show profile and unified glossary under shows/<series_slug>/."""

    def __init__(self, directory: Path | str, series_name: str | None = None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.series_name = series_name or self.directory.name
        self.profile_path = self.directory / "profile.json"
        self.glossary_path = self.directory / "glossary.json"

        self.profile = self._load_or_init_profile()
        self.glossary = ShowGlossary.load(
            self.glossary_path,
            series_name=self.profile.series_name,
            name_style=self.profile.name_style,
        )

    def _load_or_init_profile(self) -> ShowProfile:
        if self.profile_path.exists():
            raw = json.loads(self.profile_path.read_text(encoding="utf-8-sig"))
            return ShowProfile.from_dict(raw, series_name=self.series_name)
        profile = ShowProfile(series_name=self.series_name, display_name=self.series_name)
        atomic_json(self.profile_path, profile.to_dict())
        return profile

    def save_profile(self) -> Path:
        atomic_json(self.profile_path, self.profile.to_dict())
        self.glossary.name_style = self.profile.name_style
        return self.profile_path

    def save_glossary(self) -> Path:
        self.glossary.series_name = self.profile.series_name
        self.glossary.name_style = self.profile.name_style
        return self.glossary.save(self.glossary_path)


def _repair_comma_split_rules(raw_rules: list[str]) -> list[str]:
    """Rejoin legacy comma-split rule fragments (e.g. broken '(e.g., Sinbad, Yunan)')."""
    if not raw_rules:
        return []
    repaired: list[str] = []
    buffer: list[str] = []
    open_parens = 0
    for item in raw_rules:
        piece = item.strip()
        if not piece:
            continue
        if open_parens > 0:
            buffer.append(piece)
            open_parens += piece.count("(") - piece.count(")")
            if open_parens <= 0:
                repaired.append(", ".join(buffer))
                buffer = []
                open_parens = 0
        else:
            delta = piece.count("(") - piece.count(")")
            if delta > 0:
                buffer = [piece]
                open_parens = delta
            else:
                repaired.append(piece)
    if buffer:
        repaired.append(", ".join(buffer))
    return repaired


def _parse_legacy_character_names_file(path: Path) -> list[dict[str, Any]]:
    """Read legacy '<Show> Ep N_character_names.txt' lines into candidate glossary dicts."""
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not line.strip() or line.startswith("#") or "|" not in line:
            continue
        fields: dict[str, str] = {}
        for part in line.split("|"):
            key, sep, value = part.partition("=")
            if sep:
                fields[key.strip().casefold()] = value.strip()
        name = fields.get("name", "")
        target = fields.get("target", "")
        if not name or not target or name == "none" or target == "none":
            continue
        variants_raw = fields.get("variants", "")
        never_use = [
            v.strip()
            for v in variants_raw.split(",")
            if v.strip() and v.strip().casefold() != "none" and v.strip() != target
        ]
        entries.append({"canonical": name, "target": target, "never_use": never_use})
    return entries


def migrate_legacy_show(
    legacy_show_dir: Path | str,
    target_shows_dir: Path | str,
    legacy_output_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Import a legacy translating.py show vault into the clean ShowVault format.

    - Preserves genre, era_setting, synopsis, and repairs comma-split translation_rules.
    - Detects English-name rules and sets name_style='english' automatically.
    - Completely drops legacy AUTO_FACE spam from characters.txt.
    - Imports authored characters.json entries, character_discoveries relationships,
      and (if provided) Episode 1 character_names spellings into glossary.json.
    """
    src_dir = Path(legacy_show_dir)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Legacy show directory not found: {src_dir}")

    meta_path = src_dir / "metadata.json"
    meta: dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8-sig")) if meta_path.exists() else {}
    series_slug = slugify(str(meta.get("series_name") or src_dir.name))
    vault = ShowVault(Path(target_shows_dir) / series_slug, series_name=series_slug)

    raw_rules = meta.get("translation_rules", meta.get("rules", []))
    repaired_rules = _repair_comma_split_rules([str(r) for r in raw_rules if isinstance(r, str)])

    # Detect if user asked to keep character names in English alphabets
    name_style = "transliterate"
    if any(re.search(r"english\s+alphabet|keep.*names.*english|do\s+not\s+transliterate", r, re.IGNORECASE) for r in repaired_rules):
        name_style = "english"

    vault.profile.genre = [str(g).strip() for g in (meta.get("genre") or []) if isinstance(g, str) and g.strip()]
    vault.profile.era_setting = str(meta.get("era_setting") or "").strip()
    vault.profile.synopsis = str(meta.get("synopsis") or "").strip()
    vault.profile.custom_instructions = repaired_rules
    vault.profile.name_style = name_style
    vault.save_profile()

    imported_entries = 0
    imported_rels = 0

    # 1. Authored characters.json (ignoring observed_faces spam)
    chars_path = src_dir / "characters.json"
    if chars_path.exists():
        cdata = json.loads(chars_path.read_text(encoding="utf-8-sig"))
        for _cid, record in (cdata.get("characters") or {}).items():
            if not isinstance(record, dict):
                continue
            name = str(record.get("name") or "").strip()
            target = str(record.get("burmese_name") or "").strip()
            if name and target:
                note = str(record.get("title_position") or "").strip()
                entry = GlossaryEntry(
                    canonical=name,
                    target=target,
                    category="character",
                    notes=note,
                    locked=True,
                    self_pronoun=str(record.get("burmese_speaker_pronoun") or "").strip(),
                    polite_particle=str(record.get("polite_particle") or "").strip(),
                )
                _, action = vault.glossary.upsert_entry(entry, overwrite_locked=True)
                if action == "added":
                    imported_entries += 1
        for rel in cdata.get("relationships") or []:
            if not isinstance(rel, dict) or rel.get("provenance") == "rank_inference":
                continue
            try:
                if vault.glossary.upsert_relationship(
                    RelationshipEntry.from_dict(
                        {
                            "source": rel.get("source"),
                            "target": rel.get("target"),
                            "relation": rel.get("relation_to_target"),
                            "authority": rel.get("authority_status", "Unknown"),
                            "speaker_pronoun": rel.get("burmese_speaker_pronoun", ""),
                            "listener_address": rel.get("burmese_listener_address", ""),
                        }
                    )
                ):
                    imported_rels += 1
            except ValueError:
                continue

    # 2. Relationships from character_discoveries.txt (ignores AUTO_FACE completely)
    disc_path = src_dir / "character_discoveries.txt"
    if disc_path.exists():
        for line in disc_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if line.startswith("AUTO_DISCOVERY |"):
                try:
                    rec = json.loads(line.partition("|")[2].strip())
                except ValueError:
                    continue
                if rec.get("kind") == "relationship":
                    obs = rec.get("observations") or [{}]
                    auth = (obs[0] if isinstance(obs[0], dict) else {}).get("authority_status", "Unknown")
                    try:
                        if vault.glossary.upsert_relationship(
                            RelationshipEntry.from_dict(
                                {
                                    "source": rec.get("source"),
                                    "target": rec.get("target"),
                                    "relation": rec.get("relation_to_target"),
                                    "authority": auth,
                                }
                            )
                        ):
                            imported_rels += 1
                    except ValueError:
                        continue
            elif "|" in line and "source=" in line.casefold() and "burmese=" in line.casefold():
                fields = {}
                for part in line.split("|"):
                    k, sep, v = part.partition("=")
                    if sep:
                        fields[k.strip().casefold()] = v.strip()
                if fields.get("source") and fields.get("burmese"):
                    entry = GlossaryEntry(canonical=fields["source"], target=fields["burmese"], locked=True)
                    _, action = vault.glossary.upsert_entry(entry, overwrite_locked=True)
                    if action == "added":
                        imported_entries += 1

    # 3. Optional legacy output *_character_names.txt (earliest episode wins as canonical spelling)
    if legacy_output_dir is not None and Path(legacy_output_dir).is_dir():
        name_files = sorted(Path(legacy_output_dir).glob("*_character_names.txt"))
        for nf in name_files:
            for item in _parse_legacy_character_names_file(nf):
                # Fold legacy OCR-typo rows that already share the exact same target spelling
                by_target = next(
                    (e for e in vault.glossary.entries if e.target == item["target"]),
                    None,
                )
                if by_target is not None:
                    if item["canonical"] != by_target.canonical and item["canonical"] not in by_target.aliases:
                        by_target.aliases.append(item["canonical"])
                    for bad in item["never_use"]:
                        if bad and bad != by_target.target and bad not in by_target.never_use:
                            by_target.never_use.append(bad)
                    continue
                entry = GlossaryEntry(
                    canonical=item["canonical"],
                    target=item["target"],
                    never_use=item["never_use"],
                    locked=True,
                    first_episode=nf.stem,
                )
                _, action = vault.glossary.upsert_entry(entry, overwrite_locked=False)
                if action == "added":
                    imported_entries += 1

    vault.save_glossary()
    return {
        "series_name": vault.profile.series_name,
        "profile_path": str(vault.profile_path),
        "glossary_path": str(vault.glossary_path),
        "name_style": vault.profile.name_style,
        "rules_count": len(vault.profile.custom_instructions),
        "entries_imported": imported_entries,
        "relationships_imported": imported_rels,
    }
