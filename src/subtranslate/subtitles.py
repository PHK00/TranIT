"""Subtitle parsing (SRT, VTT, ASS/SSA), secondary alignment, atomic export, and verification."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .language_rules import BURMESE_SCRIPT_RE, FORBIDDEN_BURMESE_PUNCT, clean_translation, is_burmese
from .models import Cue, TranslationResult

TIMING_RE = re.compile(r"^(\d{2,}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2,}:\d{2}:\d{2}[,.]\d{3})([^\r\n]*)$")
ASS_OVERRIDE_RE = re.compile(r"\{[^{}]*\}")
ASS_DRAWING_RE = re.compile(r"(?i)(?:^|\\p\d+\s*)m\s+-?\d+(?:\s+-?\d+){2,}")


def atomic_text(path: Path | str, text: str) -> None:
    """Write UTF-8 text atomically via temp file + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=target.parent, delete=False
        ) as handle:
            tmp_name = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def atomic_json(path: Path | str, value: Any) -> None:
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_identity(path: Path | str) -> dict[str, Any]:
    resolved = Path(path).resolve()
    stat = resolved.stat()
    with resolved.open("rb") as handle:
        first = handle.read(1024 * 1024)
        handle.seek(max(0, stat.st_size - 1024 * 1024))
        last = handle.read(1024 * 1024)
    return {
        "path": str(resolved),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sample_sha256": hashlib.sha256(first + last).hexdigest(),
    }


def subtitle_format(path: Path | str) -> str:
    suffix = Path(path).suffix.casefold()
    if suffix in {".ass", ".ssa"}:
        return "ass"
    if suffix == ".vtt":
        return "vtt"
    if suffix == ".srt":
        return "srt"
    raise ValueError(f"Unsupported subtitle format: {suffix or '(none)'}; use .srt, .vtt, .ass, or .ssa")


def is_ass_drawing(text: str) -> bool:
    plain = ASS_OVERRIDE_RE.sub("", text).lstrip()
    return bool(
        re.match(r"(?i)^m\s+-?\d", plain)
        or (
            re.search(r"\{\\p[1-9]\d*\}", text, re.IGNORECASE)
            and re.search(r"(?i)(?:^|\s)m\s+-?\d", plain)
        )
        or ASS_DRAWING_RE.search(text)
    )


def extract_ass_overrides(text: str) -> tuple[str, tuple[str, ...]]:
    """Replace ASS override blocks with stable placeholder markers."""
    tags: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        tags.append(match.group(0))
        return f"⟦ASS_TAG_{len(tags) - 1}⟧"

    return ASS_OVERRIDE_RE.sub(_replace, text), tuple(tags)


def reinject_ass_overrides(text: str, tags: tuple[str, ...]) -> str:
    if not tags:
        return text
    missing: list[str] = []
    for idx, tag in enumerate(tags):
        marker = f"⟦ASS_TAG_{idx}⟧"
        if marker in text:
            text = text.replace(marker, tag)
        else:
            missing.append(tag)
    return "".join(missing) + text


def strip_ass_tags(text: str) -> str:
    text = ASS_OVERRIDE_RE.sub("", text)
    text = re.sub(r"⟦ASS_TAG_\d+⟧", "", text)
    return re.sub(r"\\[Nn]", " ", text).strip()


def timestamp_ms(value: str) -> int:
    hours, minutes, seconds, milliseconds = map(int, re.split(r"[:,.]", value.strip()))
    if minutes > 59 or seconds > 59:
        raise ValueError(f"Invalid timestamp: {value}")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + milliseconds


def _ass_timestamp_ms(value: str) -> int:
    match = re.fullmatch(r"\s*(\d+):(\d{1,2}):(\d{1,2})[.:](\d{1,2})\s*", value)
    if not match:
        raise ValueError(f"Invalid ASS timestamp: {value}")
    hours, minutes, seconds, centis = map(int, match.groups())
    if minutes > 59 or seconds > 59:
        raise ValueError(f"Invalid ASS timestamp: {value}")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + centis * 10


def _parse_srt_blocks(text: str, source_format: str = "srt") -> list[Cue]:
    cues: list[Cue] = []
    indices: set[int] = set()
    previous_start = -1
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError("The subtitle file is empty")
    for position, block in enumerate(re.split(r"\n[ \t]*\n+", normalized), 1):
        lines = block.splitlines()
        if len(lines) < 3 or not lines[0].strip().isdigit():
            raise ValueError(f"Malformed SRT block {position}: expected index, timing, and text")
        index = int(lines[0].strip())
        timing = lines[1].strip()
        match = TIMING_RE.fullmatch(timing)
        if not match:
            raise ValueError(f"Invalid timing in subtitle {index}: {timing!r}")
        start, end = timestamp_ms(match.group(1)), timestamp_ms(match.group(2))
        source = "\n".join(lines[2:]).strip()
        if index in indices or index <= 0 or start >= end or start < previous_start or not source:
            raise ValueError(f"Invalid, duplicate, or out-of-order subtitle {index}")
        indices.add(index)
        previous_start = start
        cues.append(Cue(index=index, start_ms=start, end_ms=end, text=source, timing=timing, source_format=source_format))
    if not cues:
        raise ValueError("The subtitle file is empty")
    return cues


def parse_srt(path: Path | str, encoding: str = "utf-8-sig") -> list[Cue]:
    text = Path(path).read_text(encoding=encoding)
    return _parse_srt_blocks(text, source_format="srt")


def parse_vtt(path: Path | str, encoding: str = "utf-8-sig") -> list[Cue]:
    """Parse WebVTT entirely in memory without touching the input directory."""
    text = Path(path).read_text(encoding=encoding).replace("\r\n", "\n").replace("\r", "\n").strip()
    if text.casefold().startswith("webvtt"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
    blocks: list[str] = []
    for block in re.split(r"\n[ \t]*\n+", text):
        lines = block.splitlines()
        timing_idx = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_idx is None:
            continue
        raw_timing = lines[timing_idx].strip()
        # Normalize MM:SS.mmm to 00:MM:SS,mmm and HH:MM:SS.mmm to HH:MM:SS,mmm
        parts = raw_timing.split("-->", 1)
        left = parts[0].strip()
        right_and_settings = parts[1].strip().split(" ", 1)
        right = right_and_settings[0].strip()
        settings = (" " + right_and_settings[1]) if len(right_and_settings) > 1 else ""
        if left.count(":") == 1:
            left = "00:" + left
        if right.count(":") == 1:
            right = "00:" + right
        timing = f"{left.replace('.', ',')} --> {right.replace('.', ',')}{settings}"
        source = "\n".join(lines[timing_idx + 1 :]).strip()
        if not source:
            continue
        ident = lines[0].strip() if timing_idx > 0 else str(len(blocks) + 1)
        if not ident.isdigit():
            ident = str(len(blocks) + 1)
        blocks.append(f"{ident}\n{timing}\n{source}")
    if not blocks:
        raise ValueError("The VTT file contains no cues")
    return _parse_srt_blocks("\n\n".join(blocks), source_format="vtt")


def parse_ass(path: Path | str, encoding: str = "utf-8-sig") -> list[Cue]:
    """Parse Dialogue events from ASS/SSA, skipping Comment and vector drawings."""
    lines = Path(path).read_text(encoding=encoding).replace("\r\n", "\n").replace("\r", "\n").splitlines()
    section = ""
    fields: list[str] = []
    cues: list[Cue] = []
    event_index = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.casefold()
            continue
        if section != "[events]":
            continue
        if stripped.casefold().startswith("format:"):
            fields = [item.strip().casefold() for item in stripped.split(":", 1)[1].split(",")]
            continue
        if not fields:
            continue
        lower = stripped.casefold()
        if not (lower.startswith("dialogue:") or lower.startswith("comment:")):
            continue
        if lower.startswith("comment:"):
            continue
        values = stripped.split(":", 1)[1].lstrip().split(",", len(fields) - 1)
        record = dict(zip(fields, values))
        raw_text = record.get("text", "")
        if is_ass_drawing(raw_text):
            continue
        try:
            start = _ass_timestamp_ms(record["start"])
            end = _ass_timestamp_ms(record["end"])
        except KeyError as exc:
            raise ValueError("ASS Events Format must include Start and End") from exc
        if start >= end:
            raise ValueError(f"ASS dialogue start must precede end: {record['start']} -> {record['end']}")
        protected, tags = extract_ass_overrides(raw_text)
        event_index += 1
        timing = f"{record['start'].strip()} --> {record['end'].strip()}"
        cues.append(
            Cue(
                index=event_index,
                start_ms=start,
                end_ms=end,
                text=protected,
                timing=timing,
                source_format="ass",
                format_data=(tuple(fields), tuple(values), tags),
            )
        )
    if not cues:
        raise ValueError("The ASS/SSA file contains no translatable dialogue events")
    return cues


def parse_subtitles(path: Path | str, encoding: str = "utf-8-sig") -> list[Cue]:
    kind = subtitle_format(path)
    if kind == "ass":
        return parse_ass(path, encoding=encoding)
    if kind == "vtt":
        return parse_vtt(path, encoding=encoding)
    return parse_srt(path, encoding=encoding)


def clean_pass0_cues(cues: list[Cue]) -> list[Cue]:
    """Strip ASS override tags/drawings for Pass 0 full-episode reading."""
    cleaned: list[Cue] = []
    for cue in cues:
        text = strip_ass_tags(cue.text) if cue.source_format == "ass" else cue.text.strip()
        if cue.source_format == "ass" and (ASS_DRAWING_RE.search(text) or text.lstrip().startswith("m ")):
            continue
        if text:
            cleaned.append(Cue(cue.index, cue.start_ms, cue.end_ms, text, cue.timing, cue.source_format))
    return cleaned


def align_secondary(primary: list[Cue], secondary: list[Cue]) -> dict[int, list[str]]:
    """Map each primary cue index to overlapping secondary cue texts (positive overlap only)."""
    aligned: dict[int, list[str]] = {}
    cursor = 0
    active: list[Cue] = []
    for cue in primary:
        while cursor < len(secondary) and secondary[cursor].start_ms < cue.end_ms:
            active.append(secondary[cursor])
            cursor += 1
        active = [item for item in active if item.end_ms > cue.start_ms]
        matches: list[str] = []
        for item in active:
            overlap = min(cue.end_ms, item.end_ms) - max(cue.start_ms, item.start_ms)
            if overlap > 0:
                text = strip_ass_tags(item.text) if item.source_format == "ass" else item.text.strip()
                if text:
                    matches.append(text)
        aligned[cue.index] = matches
    return aligned


def export_ass(
    cues: list[Cue],
    results: dict[int, TranslationResult],
    source_path: Path | str,
    output_path: Path | str,
    language: str,
    strip_burmese_punctuation: bool = True,
) -> Path:
    """Export translated ASS/SSA while preserving script headers, styles, comments, and drawings."""
    lines = Path(source_path).read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    replacements: dict[int, str] = {}
    for cue in cues:
        fields, values, tags = cue.format_data if len(cue.format_data) == 3 else ((), (), ())
        record = dict(zip(fields, values))
        result = results.get(cue.index)
        raw_translation = result.translation if result else re.sub(r"⟦ASS_TAG_\d+⟧", "", cue.text)
        translated = clean_translation(raw_translation, language, strip_burmese_punctuation)
        record["text"] = reinject_ass_overrides(translated, tags if isinstance(tags, tuple) else ())
        replacements[cue.index] = "Dialogue: " + ",".join(record.get(f, "") for f in fields)

    section = ""
    fields_list: list[str] = []
    cue_idx = 0
    rendered: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.casefold()
        if section == "[events]" and stripped.casefold().startswith("format:"):
            fields_list = [item.strip().casefold() for item in stripped.split(":", 1)[1].split(",")]
            rendered.append(line)
            continue
        if section == "[events]" and stripped.casefold().startswith("dialogue:"):
            values_list = stripped.split(":", 1)[1].split(",", len(fields_list) - 1)
            rec = dict(zip(fields_list, values_list))
            if is_ass_drawing(rec.get("text", "")):
                rendered.append(line)
            else:
                cue_idx += 1
                rendered.append(replacements.get(cue_idx, line))
        else:
            rendered.append(line)
    out = Path(output_path)
    atomic_text(out, "\n".join(rendered) + "\n")
    return out


def export_subtitles(
    cues: list[Cue],
    results: dict[int, TranslationResult],
    output_path: Path | str,
    language: str,
    formats: tuple[str, ...] | list[str] = ("srt", "vtt"),
    partial: bool = False,
    source_path: Path | str | None = None,
    strip_burmese_punctuation: bool = True,
) -> list[Path]:
    """Export translated subtitles in requested formats, preserving exact primary indices and timing."""
    out = Path(output_path)
    stem = out.with_suffix("")
    if partial:
        stem = stem.with_name(stem.name + ".partial")

    translated_pairs: list[tuple[Cue, str]] = []
    for cue in cues:
        if cue.index not in results:
            continue
        text = clean_translation(results[cue.index].translation, language, strip_burmese_punctuation)
        translated_pairs.append((cue, text))

    if not partial and len(translated_pairs) != len(cues):
        raise ValueError(f"Refusing to export incomplete final translation ({len(translated_pairs)}/{len(cues)})")

    written: list[Path] = []
    for fmt in dict.fromkeys(f.lower().lstrip(".") for f in formats):
        dest = Path(f"{stem}.{fmt}")
        if fmt == "ass":
            if source_path is None:
                raise ValueError("source_path is required for ASS export")
            export_ass(cues, results, source_path, dest, language, strip_burmese_punctuation)
            written.append(dest)
            continue

        blocks: list[str] = []
        for cue, text in translated_pairs:
            timing = cue.timing
            if fmt == "vtt":
                match = TIMING_RE.fullmatch(timing)
                if match:
                    timing = f"{match.group(1).replace(',', '.')} --> {match.group(2).replace(',', '.')}{match.group(3)}"
            blocks.append(f"{cue.index}\n{timing}\n{text}\n")
        header = "WEBVTT\n\n" if fmt == "vtt" else ""
        atomic_text(dest, header + "\n".join(blocks))
        written.append(dest)
    return written


def verify_subtitles(
    source_path: Path | str,
    translated_path: Path | str,
    language: str = "Burmese",
    limit: int | None = None,
    strip_burmese_punctuation: bool = True,
) -> dict[str, Any]:
    """Structurally validate translated subtitles against source timing, coverage, and rules."""
    if limit is not None and limit <= 0:
        raise ValueError("Verification limit must be positive")
    source = parse_subtitles(source_path)
    if limit:
        source = source[:limit]
    translated = parse_subtitles(translated_path)
    source_by_index = {cue.index: cue for cue in source}
    translated_by_index = {cue.index: cue for cue in translated}

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    missing = sorted(set(source_by_index) - set(translated_by_index))
    extra = sorted(set(translated_by_index) - set(source_by_index))
    if missing:
        errors.append({"kind": "missing_indices", "indices": missing})
    if extra:
        errors.append({"kind": "unexpected_indices", "indices": extra})

    for cue in translated:
        original = source_by_index.get(cue.index)
        if original is None:
            continue
        if cue.timing != original.timing:
            errors.append({"kind": "timing_mismatch", "index": cue.index})
        if "\ufffd" in cue.text:
            errors.append({"kind": "replacement_character", "index": cue.index})
        if is_burmese(language):
            if strip_burmese_punctuation and FORBIDDEN_BURMESE_PUNCT.search(cue.text):
                errors.append({"kind": "forbidden_burmese_punctuation", "index": cue.index})
            if not BURMESE_SCRIPT_RE.search(cue.text):
                warnings.append({"kind": "no_myanmar_script", "index": cue.index})
        if len(cue.text.splitlines()) > 2:
            warnings.append({"kind": "more_than_two_lines", "index": cue.index})
        if cue.text == original.text and re.search(r"[A-Za-z]{2}", cue.text):
            warnings.append({"kind": "unchanged_source", "index": cue.index})
        src_tags = sorted(re.findall(r"</?(?:i|b|u)>", original.text, flags=re.IGNORECASE))
        tgt_tags = sorted(re.findall(r"</?(?:i|b|u)>", cue.text, flags=re.IGNORECASE))
        if src_tags != tgt_tags:
            warnings.append({"kind": "formatting_tags_changed", "index": cue.index})

    return {
        "source_count": len(source),
        "translated_count": len(translated),
        "structurally_valid": not errors,
        "errors": errors,
        "warnings": warnings,
    }
