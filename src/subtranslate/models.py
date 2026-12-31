"""Core data models for subtitle translation, show profiles, glossaries, and telemetry."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .language_rules import is_generic_kinship_or_title


def single_locked_form(value: str | None) -> str:
    """Enforce a single locked spelling/pronoun by stripping accidental 'A / B' slash options."""
    raw = str(value or "").strip()
    if not raw or raw.casefold() in {"none", "null", "n/a", "unknown"}:
        return ""
    # If an LLM outputs "အစ်ကိုတော်/နောင်တော်" or "ငါ | ကျုပ်", lock only the first form.
    first = re.split(r"\s*[/|]\s*", raw, maxsplit=1)[0].strip()
    return first


@dataclass(frozen=True)
class Cue:
    """One subtitle cue from SRT, VTT, or ASS/SSA."""

    index: int
    start_ms: int
    end_ms: int
    text: str
    timing: str
    source_format: str = "srt"
    format_data: tuple[Any, ...] = ()

    def payload(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "timing": self.timing,
        }

    def compact_payload(self) -> dict[str, Any]:
        return {"i": self.index, "t": self.text}


@dataclass
class ShowProfile:
    """Persistent per-show profile and user translation rules.

    Unlike comma-split strings, ``custom_instructions`` preserves each user rule
    verbatim so commas inside examples or sentences are never mangled.
    """

    series_name: str
    display_name: str = ""
    source_language: str = ""
    target_language: str = "Burmese"
    genre: list[str] = field(default_factory=list)
    era_setting: str = ""
    synopsis: str = ""
    name_style: str = "transliterate"  # "transliterate" | "keep_original" | "english" | "custom"
    tone_style: str = ""
    burmese_strip_punctuation: bool = True
    custom_instructions: list[str] = field(default_factory=list)
    version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "series_name": self.series_name,
            "display_name": self.display_name or self.series_name,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "genre": list(self.genre),
            "era_setting": self.era_setting,
            "synopsis": self.synopsis,
            "name_style": self.name_style,
            "tone_style": self.tone_style,
            "burmese_strip_punctuation": self.burmese_strip_punctuation,
            "custom_instructions": list(self.custom_instructions),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], series_name: str | None = None) -> ShowProfile:
        resolved_name = series_name or str(data.get("series_name") or "").strip()
        if not resolved_name:
            raise ValueError("ShowProfile requires a nonempty series_name")
        name_style = str(data.get("name_style") or "transliterate").strip().casefold()
        if name_style not in {"transliterate", "keep_original", "english", "custom"}:
            raise ValueError(f"Unsupported name_style: {name_style!r}")
        raw_rules = data.get("custom_instructions")
        if raw_rules is None:
            raw_rules = data.get("translation_rules", data.get("rules", []))
        rules = [str(r).strip() for r in raw_rules if isinstance(r, str) and r.strip()]
        genre = [str(g).strip() for g in (data.get("genre") or []) if isinstance(g, str) and g.strip()]
        return cls(
            series_name=resolved_name,
            display_name=str(data.get("display_name") or resolved_name).strip(),
            source_language=str(data.get("source_language") or "").strip(),
            target_language=str(data.get("target_language") or "Burmese").strip(),
            genre=genre,
            era_setting=str(data.get("era_setting") or "").strip(),
            synopsis=str(data.get("synopsis") or "").strip(),
            name_style=name_style,
            tone_style=str(data.get("tone_style") or "").strip(),
            burmese_strip_punctuation=bool(data.get("burmese_strip_punctuation", True)),
            custom_instructions=rules,
            version=int(data.get("version", 1)),
        )


@dataclass
class GlossaryEntry:
    """One locked entity (character, place, faction, title, or recurring term)."""

    canonical: str
    target: str
    category: str = "character"  # character | place | faction | title | term
    aliases: list[str] = field(default_factory=list)
    never_use: list[str] = field(default_factory=list)
    notes: str = ""
    locked: bool = True
    first_episode: str = ""
    # Character-only locked pronoun profile (empty for places/factions/terms)
    gender: str = ""  # "male" | "female" | "unknown" | ""
    self_pronoun: str = ""
    polite_particle: str = ""

    def all_source_forms(self) -> list[str]:
        forms: list[str] = []
        for item in [self.canonical, *self.aliases]:
            cleaned = item.strip()
            if cleaned and cleaned not in forms:
                forms.append(cleaned)
        return forms

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "canonical": self.canonical,
            "target": self.target,
            "category": self.category,
            "aliases": list(self.aliases),
            "never_use": list(self.never_use),
            "notes": self.notes,
            "locked": self.locked,
            "first_episode": self.first_episode,
        }
        if self.gender:
            data["gender"] = self.gender
        if self.self_pronoun:
            data["self_pronoun"] = self.self_pronoun
        if self.polite_particle:
            data["polite_particle"] = self.polite_particle
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GlossaryEntry:
        canonical = str(data.get("canonical") or "").strip()
        target = single_locked_form(data.get("target"))
        if not canonical or not target:
            raise ValueError("GlossaryEntry requires nonempty canonical and target")
        category = str(data.get("category") or "character").strip().casefold()
        if category not in {"character", "place", "faction", "title", "term"}:
            category = "term"
        aliases = [
            str(a).strip()
            for a in (data.get("aliases") or [])
            if isinstance(a, str)
            and a.strip()
            and str(a).strip() != canonical
            and not (category == "character" and is_generic_kinship_or_title(str(a)))
        ]
        never_use = [
            str(n).strip()
            for n in (data.get("never_use") or [])
            if isinstance(n, str) and n.strip() and str(n).strip() != target
        ]
        raw_gender = str(data.get("gender") or "").strip().casefold()
        gender = raw_gender if raw_gender in {"male", "female", "unknown"} else ""
        return cls(
            canonical=canonical,
            target=target,
            category=category,
            aliases=list(dict.fromkeys(aliases)),
            never_use=list(dict.fromkeys(never_use)),
            notes=str(data.get("notes") or "").strip(),
            locked=bool(data.get("locked", True)),
            first_episode=str(data.get("first_episode") or "").strip(),
            gender=gender if category == "character" else "",
            self_pronoun=single_locked_form(data.get("self_pronoun")) if category == "character" else "",
            polite_particle=single_locked_form(data.get("polite_particle")) if category == "character" else "",
        )


@dataclass
class RelationshipEntry:
    """Directional relationship between two characters with locked single-choice target-language pronouns."""

    source: str
    target: str
    relation: str
    authority: str = "Unknown"  # Superior | Subordinate | Equal | Unknown
    speaker_pronoun: str = ""
    listener_address: str = ""
    polite_particle: str = ""
    forbid_informal: bool | None = None
    forbidden_pronouns: list[str] = field(default_factory=list)
    speech_note: str = ""
    locked: bool = True

    def __post_init__(self) -> None:
        if self.forbid_informal is None:
            self.forbid_informal = self.authority == "Subordinate"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "source": self.source,
            "target": self.target,
            "relation": self.relation,
            "authority": self.authority,
            "locked": self.locked,
        }
        if self.speaker_pronoun:
            data["speaker_pronoun"] = self.speaker_pronoun
        if self.listener_address:
            data["listener_address"] = self.listener_address
        if self.polite_particle:
            data["polite_particle"] = self.polite_particle
        if self.forbid_informal:
            data["forbid_informal"] = True
        if self.forbidden_pronouns:
            data["forbidden_pronouns"] = list(self.forbidden_pronouns)
        if self.speech_note:
            data["speech_note"] = self.speech_note
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RelationshipEntry:
        source = str(data.get("source") or "").strip()
        target = str(data.get("target") or "").strip()
        relation = str(data.get("relation") or "").strip()
        if not source or not target or not relation or source == target:
            raise ValueError("RelationshipEntry requires distinct source, target, and relation")
        raw_auth = str(data.get("authority") or "Unknown").strip().casefold()
        auth_map = {"superior": "Superior", "subordinate": "Subordinate", "equal": "Equal", "unknown": "Unknown"}
        authority = auth_map.get(raw_auth, "Unknown")
        default_forbid = authority == "Subordinate"
        forbid = bool(data.get("forbid_informal", default_forbid))
        forbidden = [
            str(item).strip()
            for item in (data.get("forbidden_pronouns") or [])
            if isinstance(item, str) and item.strip()
        ]
        return cls(
            source=source,
            target=target,
            relation=relation,
            authority=authority,
            speaker_pronoun=single_locked_form(data.get("speaker_pronoun")),
            listener_address=single_locked_form(data.get("listener_address")),
            polite_particle=single_locked_form(data.get("polite_particle")),
            forbid_informal=forbid,
            forbidden_pronouns=list(dict.fromkeys(forbidden)),
            speech_note=str(data.get("speech_note") or "").strip(),
            locked=bool(data.get("locked", True)),
        )


@dataclass
class TranslationResult:
    """Stored translation for a single cue."""

    index: int
    translation: str
    speaker: str = ""
    listener: str = ""
    quality_flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"index": self.index, "translation": self.translation}
        if self.speaker:
            data["speaker"] = self.speaker
        if self.listener:
            data["listener"] = self.listener
        if self.quality_flags:
            data["quality_flags"] = list(self.quality_flags)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TranslationResult:
        return cls(
            index=int(data["index"]),
            translation=str(data["translation"]),
            speaker=str(data.get("speaker") or ""),
            listener=str(data.get("listener") or ""),
            quality_flags=list(data.get("quality_flags") or []),
        )


@dataclass
class UsageSummary:
    """Measured token, cache, and optional cost telemetry across a run."""

    calls: int = 0
    pass0_calls: int = 0
    worker_calls: int = 0
    repair_calls: int = 0
    retries: int = 0
    rate_limits: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    request_bytes: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def cache_hit_rate(self) -> float:
        if self.prompt_tokens <= 0:
            return 0.0
        return self.cached_tokens / self.prompt_tokens

    def estimated_cost_usd(
        self,
        input_price_per_m: float | None = None,
        cached_input_price_per_m: float | None = None,
        output_price_per_m: float | None = None,
    ) -> float | None:
        if input_price_per_m is None or output_price_per_m is None:
            return None
        uncached = max(0, self.prompt_tokens - self.cached_tokens)
        cached_price = cached_input_price_per_m if cached_input_price_per_m is not None else input_price_per_m
        return (
            (uncached / 1_000_000.0) * input_price_per_m
            + (self.cached_tokens / 1_000_000.0) * cached_price
            + (self.completion_tokens / 1_000_000.0) * output_price_per_m
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "pass0_calls": self.pass0_calls,
            "worker_calls": self.worker_calls,
            "repair_calls": self.repair_calls,
            "retries": self.retries,
            "rate_limits": self.rate_limits,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cache_hit_rate": round(self.cache_hit_rate, 4),
            "request_bytes": self.request_bytes,
        }
