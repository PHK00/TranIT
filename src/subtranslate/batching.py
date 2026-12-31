"""Scene-gap and split-sentence batching designed for minimal API overhead and maximal dialogue continuity."""

from __future__ import annotations

import re
from typing import Iterable

from .models import Cue

TRAILING_CONJUNCTION_RE = re.compile(
    r"(?:\b(?:and|but|or|because|so|if|when|while|that|to|for|with|then|than|as)\b|[,;:—-])\s*$",
    re.IGNORECASE,
)
SENTENCE_END_RE = re.compile(r"[.!?。！？။][\"')\]]?$")


def heuristic_split_pairs(cues: list[Cue], max_gap_ms: int = 2500) -> list[tuple[int, int]]:
    """Identify adjacent cues that belong to one unfinished sentence."""
    pairs: list[tuple[int, int]] = []
    for left, right in zip(cues, cues[1:]):
        text = re.sub(r"</?(?:i|b|u)>", "", left.text).strip()
        incomplete = (
            text.endswith(("...", "…"))
            or bool(TRAILING_CONJUNCTION_RE.search(text))
            or not bool(SENTENCE_END_RE.search(text))
        )
        if incomplete and (right.start_ms - left.end_ms) <= max_gap_ms:
            pairs.append((left.index, right.index))
    return pairs


def normalize_split_pairs(cues: list[Cue], pairs: Iterable[tuple[int, int] | list[int]] | None) -> set[tuple[int, int]]:
    positions = {cue.index: idx for idx, cue in enumerate(cues)}
    valid: set[tuple[int, int]] = set()
    for pair in pairs or ():
        if len(pair) != 2:
            continue
        left, right = pair[0], pair[1]
        if type(left) is int and type(right) is int and left in positions and right in positions:
            if positions[right] == positions[left] + 1:
                valid.add((left, right))
    return valid


def build_dialogue_batches(
    cues: list[Cue],
    batch_size: int = 30,
    max_batch_size: int | None = None,
    max_seconds: float = 180.0,
    scene_gap: float = 10.0,
    soft_gap: float = 2.5,
    min_scene_split_size: int | None = None,
    forced_pairs: Iterable[tuple[int, int] | list[int]] | None = None,
) -> list[list[Cue]]:
    """Group cues into cost-efficient, dialogue-coherent batches.

    Unlike legacy shot-cut batching (which broke every 1-2 cues on camera cuts),
    this groups whole conversations (default ~30 cues) and prefers breaking cleanly
    at natural silence/scene gaps without severing split sentences.
    """
    if not 1 <= batch_size <= 80:
        raise ValueError("batch_size must be between 1 and 80")
    hard_cap = max_batch_size if max_batch_size is not None else min(80, max(batch_size + 10, int(batch_size * 1.4)))
    if hard_cap < batch_size:
        raise ValueError("max_batch_size cannot be less than batch_size")
    if max_seconds <= 0 or scene_gap <= 0:
        raise ValueError("Timing limits must be positive")

    joined = normalize_split_pairs(cues, forced_pairs)
    soft_threshold = max(1, int(batch_size * 0.75))
    min_scene_size = min_scene_split_size if min_scene_split_size is not None else max(1, min(15, batch_size // 2))

    batches: list[list[Cue]] = []
    current: list[Cue] = []

    for cue in cues:
        if not current:
            current.append(cue)
            continue

        prev = current[-1]
        gap_s = (cue.start_ms - prev.end_ms) / 1000.0
        span_s = (cue.end_ms - current[0].start_ms) / 1000.0
        force_join = (prev.index, cue.index) in joined

        at_hard_cap = len(current) >= hard_cap
        at_target = len(current) >= batch_size or span_s > max_seconds
        at_scene_break = gap_s >= scene_gap and len(current) >= min_scene_size
        at_soft_break = len(current) >= soft_threshold and gap_s >= soft_gap

        should_split = at_hard_cap or (not force_join and (at_target or at_scene_break or at_soft_break))
        if should_split:
            batches.append(current)
            current = [cue]
        else:
            current.append(cue)

    if current:
        batches.append(current)
    return batches
