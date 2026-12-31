"""Sticky-affinity API key pool, resilient OpenAI-compatible client, JSON repair, and usage telemetry."""

from __future__ import annotations

import json
import logging
import math
import random
import re
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from .config import parse_api_keys, validate_base_url
from .language_rules import clean_translation
from .models import Cue, TranslationResult, UsageSummary

LOG = logging.getLogger("subtranslate")

TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504, 520}
DEAD_KEY_STATUSES = {401, 402, 403}


class ProviderError(RuntimeError):
    """Non-recoverable provider or response error."""


class PoolExhaustedError(ProviderError):
    """All configured API keys are dead or unauthorized."""


class PoolCancelledError(ProviderError):
    """Work was cancelled by user interruption or fatal sibling failure."""


def retry_after_seconds(value: str | None, fallback: float) -> float:
    if not isinstance(value, str) or not value.strip():
        return fallback
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return fallback
    return min(300.0, max(0.0, seconds)) if math.isfinite(seconds) else fallback


def extract_provider_text(content: Any) -> str:
    """Normalize OpenAI-compatible string or multipart message content into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    raise ValueError("Provider message content was not text")


def parse_json_lenient(text: str) -> Any:
    """Parse JSON while safely recovering markdown fences, preamble prose, and trailing commas."""
    if not isinstance(text, str):
        raise ValueError("Response content must be text")
    cleaned = text.strip().lstrip("\ufeff")
    fence = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
    if fence:
        cleaned = fence.group(1)
    else:
        cleaned = re.sub(r"^\s*```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```\s*$", "", cleaned)

    if not cleaned.lstrip().startswith(("{", "[")):
        candidates = [pos for pos in (cleaned.find("{"), cleaned.find("[")) if pos >= 0]
        if candidates:
            cleaned = cleaned[min(candidates) :]

    # Trim trailing prose after the matching closing brace/bracket if present
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Repair unescaped internal quotes / raw newlines inside quoted strings
    repaired: list[str] = []
    inside = False
    escaped = False
    for idx, ch in enumerate(cleaned):
        if escaped:
            repaired.append(ch)
            escaped = False
        elif ch == "\\" and inside:
            repaired.append(ch)
            escaped = True
        elif ch == '"':
            if inside:
                remainder = cleaned[idx + 1 :].lstrip()
                if remainder and remainder[0] not in ",:}]":
                    repaired.append('\\"')
                    continue
            inside = not inside
            repaired.append(ch)
        elif inside and ch in "\r\n\t":
            repaired.append({"\r": "\\r", "\n": "\\n", "\t": "\\t"}[ch])
        else:
            repaired.append(ch)
    repaired_str = "".join(repaired)

    # Strip trailing commas outside string literals
    no_trailing: list[str] = []
    inside = False
    escaped = False
    for idx, ch in enumerate(repaired_str):
        if ch == '"' and not escaped:
            inside = not inside
        if ch == "," and not inside and repaired_str[idx + 1 :].lstrip().startswith(("}", "]")):
            continue
        no_trailing.append(ch)
        escaped = ch == "\\" and not escaped
        if ch != "\\":
            escaped = False

    final_text = "".join(no_trailing)
    decoder = json.JSONDecoder()
    obj, _end = decoder.raw_decode(final_text.lstrip())
    return obj


def validate_translation_response(
    payload: Any,
    cues: list[Cue],
    language: str,
    strip_burmese_punctuation: bool = True,
) -> list[TranslationResult]:
    """Validate and normalize worker output accepting both compact ('i'/'t') and full ('index'/'translation') keys."""
    if isinstance(payload, list):
        payload = {"items": payload}
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("Response must be a JSON object containing an 'items' array")

    items = payload["items"]
    by_index: dict[int, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Every item in 'items' must be an object")
        raw_idx = item.get("i", item.get("index"))
        if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
            raise ValueError(f"Item missing integer cue index: {raw_idx!r}")
        if raw_idx in by_index:
            raise ValueError(f"Duplicate cue index returned: {raw_idx}")
        by_index[raw_idx] = item

    expected = {cue.index for cue in cues}
    returned = set(by_index.keys())
    if returned != expected:
        missing = sorted(expected - returned)
        extra = sorted(returned - expected)
        raise ValueError(f"Cue coverage mismatch: missing={missing}, unexpected={extra}")

    results: list[TranslationResult] = []
    for cue in cues:
        item = by_index[cue.index]
        raw_text = item.get("t") if "t" in item else item.get("translation")
        if not isinstance(raw_text, str) or not raw_text.strip() or "-->" in raw_text:
            raise ValueError(f"Missing or invalid translation text for cue {cue.index}")
        if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in raw_text):
            raise ValueError(f"Invalid control character in translation for cue {cue.index}")
        cleaned = clean_translation(raw_text, language, strip_burmese_punctuation)
        speaker = item.get("spk", item.get("speaker", ""))
        listener = item.get("lst", item.get("listener", ""))
        results.append(
            TranslationResult(
                index=cue.index,
                translation=cleaned,
                speaker=speaker.strip() if isinstance(speaker, str) and speaker.strip() != "unknown" else "",
                listener=listener.strip() if isinstance(listener, str) and listener.strip() != "unknown" else "",
            )
        )
    return results


class KeyPoolManager:
    """Thread-safe API key pool with sticky affinity (for prompt caching) and automatic failover.

    In ``sticky`` mode (default), requests prefer the lowest-index ready key so concurrent
    workers consistently reuse the same small set of keys and achieve high provider prompt
    cache hit rates, while immediately spilling over to fresh keys on 429/5xx or 401/403.
    In ``round-robin`` mode, requests rotate evenly across all healthy keys.
    """

    def __init__(self, keys: list[str], strategy: str = "sticky"):
        cleaned = parse_api_keys(keys)
        if not cleaned:
            raise ValueError("At least one API key is required")
        if strategy not in {"sticky", "round-robin"}:
            raise ValueError(f"Unsupported key strategy: {strategy!r}")
        self.strategy = strategy
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._cancelled = threading.Event()
        self._rr_cursor = 0
        self._slots: list[dict[str, Any]] = []
        for key in cleaned:
            session = requests.Session()
            session.headers.update({"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            self._slots.append(
                {
                    "key": key,
                    "session": session,
                    "dead": False,
                    "busy": False,
                    "failures": 0,
                    "ready_at": 0.0,
                }
            )

    @property
    def size(self) -> int:
        return len(self._slots)

    def healthy_count(self) -> int:
        with self._lock:
            return sum(1 for s in self._slots if not s["dead"])

    def cancel(self) -> None:
        self._cancelled.set()
        with self._cond:
            self._cond.notify_all()

    def close(self) -> None:
        self.cancel()
        with self._lock:
            for slot in self._slots:
                slot["session"].close()

    def _acquire(self, exclude_index: int | None = None) -> int:
        with self._cond:
            while not self._cancelled.is_set():
                alive = [i for i, s in enumerate(self._slots) if not s["dead"]]
                if not alive:
                    raise PoolExhaustedError("No active API keys remain in pool")

                now = time.monotonic()
                order = (
                    list(range(len(self._slots)))
                    if self.strategy == "sticky"
                    else [((self._rr_cursor + offset) % len(self._slots)) for offset in range(len(self._slots))]
                )

                chosen: int | None = None
                fallback_same: int | None = None
                soonest_wait: float | None = None

                for idx in order:
                    slot = self._slots[idx]
                    if slot["dead"] or slot["busy"]:
                        continue
                    wait_s = slot["ready_at"] - now
                    if wait_s > 0:
                        soonest_wait = wait_s if soonest_wait is None else min(soonest_wait, wait_s)
                        continue
                    if idx == exclude_index and len(alive) > 1:
                        fallback_same = idx
                        continue
                    chosen = idx
                    break

                if chosen is None and fallback_same is not None and soonest_wait is None:
                    chosen = fallback_same

                if chosen is not None:
                    self._slots[chosen]["busy"] = True
                    if self.strategy == "round-robin":
                        self._rr_cursor = (chosen + 1) % len(self._slots)
                    return chosen

                timeout = min(soonest_wait, 0.5) if soonest_wait is not None else 0.2
                self._cond.wait(timeout=max(0.05, timeout))

            raise PoolCancelledError("API work cancelled; completed progress remains cached")

    def _release(self, index: int, *, dead: bool = False, cooldown_s: float = 0.0, succeeded: bool = False) -> None:
        with self._cond:
            slot = self._slots[index]
            slot["busy"] = False
            if dead:
                slot["dead"] = True
            elif succeeded:
                slot["failures"] = 0
                slot["ready_at"] = 0.0
            else:
                slot["failures"] += 1
                delay = cooldown_s if cooldown_s > 0 else min(60.0, float(2 ** min(slot["failures"], 6)))
                slot["ready_at"] = time.monotonic() + delay
            self._cond.notify_all()

    def post(
        self,
        url: str,
        payload: dict[str, Any],
        timeout: tuple[int, int] | int = (20, 180),
        max_transport_attempts: int = 4,
        on_rate_limit: Callable[[], None] | None = None,
    ) -> requests.Response:
        """Send an HTTP POST using a leased key, rotating quietly across keys on 429/5xx/401/403."""
        last_idx: int | None = None
        transport_tries = 0
        quota_tries = 0

        while not self._cancelled.is_set():
            idx = self._acquire(exclude_index=last_idx)
            session = self._slots[idx]["session"]
            try:
                response = session.post(url, json=payload, timeout=timeout, allow_redirects=False)
            except requests.RequestException as exc:
                self._release(idx, cooldown_s=min(30.0, float(2 ** (transport_tries + 1))))
                last_idx = idx
                transport_tries += 1
                if transport_tries >= max_transport_attempts:
                    raise ProviderError(f"Network failure or timeout after {transport_tries} attempts: {exc}") from exc
                self._sleep_cancellable((2 ** min(transport_tries, 5)) + random.uniform(0.3, 1.0))
                continue

            status = response.status_code
            if status in DEAD_KEY_STATUSES:
                response.close()
                self._release(idx, dead=True)
                LOG.warning("Dropped unauthorized/exhausted API key from pool (HTTP %s)", status)
                last_idx = idx
                continue

            if status in TRANSIENT_STATUSES:
                retry_hdr = response.headers.get("Retry-After")
                response.close()
                if status == 429:
                    cooldown = max(60.0, retry_after_seconds(retry_hdr, 60.0))
                    self._release(idx, cooldown_s=cooldown)
                    if on_rate_limit:
                        on_rate_limit()
                    quota_tries += 1
                    last_idx = idx
                    # If another key is immediately available, fail over quickly; otherwise back off gently
                    if self.healthy_count() <= 1:
                        self._sleep_cancellable(min(cooldown, 15.0))
                    else:
                        self._sleep_cancellable(random.uniform(0.2, 0.8))
                    continue

                cooldown = retry_after_seconds(retry_hdr, min(30.0, float(2 ** (transport_tries + 1))))
                self._release(idx, cooldown_s=cooldown)
                last_idx = idx
                transport_tries += 1
                if transport_tries >= max_transport_attempts:
                    raise ProviderError(f"Transient upstream error HTTP {status} persisted after {transport_tries} tries")
                self._sleep_cancellable((2 ** min(transport_tries, 5)) + random.uniform(0.3, 1.0))
                continue

            self._release(idx, succeeded=True)
            return response

        raise PoolCancelledError("API work cancelled; completed progress remains cached")

    def _sleep_cancellable(self, seconds: float) -> None:
        if self._cancelled.wait(timeout=max(0.0, seconds)):
            raise PoolCancelledError("API work cancelled; completed progress remains cached")


def fast_preflight_keys(
    base_url: str,
    keys: list[str],
    model: str,
    max_probe: int = 3,
    timeout: int = 15,
) -> list[str]:
    """Quickly probe up to ``max_probe`` keys without blocking startup on large pools.

    Advisory only: if all probes fail due to transient gateway hiccups, returns the full
    key list so real requests surface exact provider diagnostics.
    """
    cleaned = parse_api_keys(keys)
    if not cleaned:
        raise ProviderError("No API keys configured")
    url = validate_base_url(base_url) + "/chat/completions"
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 4}
    healthy: list[str] = []
    dead: set[str] = set()

    for key in cleaned[:max_probe]:
        session = requests.Session()
        session.headers.update({"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            resp = session.post(url, json=payload, timeout=(5, timeout), allow_redirects=False)
            with resp:
                if resp.ok:
                    healthy.append(key)
                elif resp.status_code in DEAD_KEY_STATUSES:
                    dead.add(key)
        except requests.RequestException:
            pass
        finally:
            session.close()

    remaining = [k for k in cleaned if k not in healthy and k not in dead]
    if healthy:
        LOG.info("API pre-flight: %d/%d sampled key(s) ready (%d additional key(s) available)", len(healthy), min(len(cleaned), max_probe), len(remaining))
        return healthy + remaining
    if len(dead) == len(cleaned):
        raise PoolExhaustedError("All probed API keys were rejected (HTTP 401/402/403)")
    LOG.warning("API pre-flight found no immediately healthy key; proceeding with %d non-dead key(s)", len(cleaned) - len(dead))
    return [k for k in cleaned if k not in dead]


class LLMClient:
    """OpenAI-compatible chat client with structured JSON recovery and live usage/cost accounting."""

    def __init__(
        self,
        base_url: str,
        pool: KeyPoolManager,
        timeout: int = 180,
        retries: int = 3,
        json_mode: bool = True,
        usage_log_path: Path | str | None = None,
    ):
        self.base_url = validate_base_url(base_url)
        self.url = self.base_url + "/chat/completions"
        self.pool = pool
        self.timeout = timeout
        self.retries = retries
        self.json_mode = json_mode
        self.usage_log_path = Path(usage_log_path) if usage_log_path else None
        self.usage = UsageSummary()
        self._usage_lock = threading.Lock()

    def _record_usage(
        self,
        request_type: str,
        model: str,
        data: dict[str, Any] | None,
        request_bytes: int,
        attempt: int,
        status: int,
    ) -> None:
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}

        pt = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else 0
        ct = usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else 0
        cached = details.get("cached_tokens") if isinstance(details.get("cached_tokens"), int) else 0

        with self._usage_lock:
            self.usage.calls += 1
            if request_type == "pass0":
                self.usage.pass0_calls += 1
            elif request_type == "repair":
                self.usage.repair_calls += 1
            else:
                self.usage.worker_calls += 1
            if attempt > 0:
                self.usage.retries += 1
            self.usage.prompt_tokens += pt
            self.usage.completion_tokens += ct
            self.usage.cached_tokens += cached
            self.usage.request_bytes += request_bytes

            if self.usage_log_path is not None:
                try:
                    self.usage_log_path.parent.mkdir(parents=True, exist_ok=True)
                    host = (urlparse(self.base_url).hostname or "unknown").lower()
                    record = {
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "type": request_type,
                        "provider": host,
                        "model": model,
                        "status": status,
                        "attempt": attempt,
                        "request_bytes": request_bytes,
                        "prompt_tokens": pt,
                        "cached_tokens": cached,
                        "completion_tokens": ct,
                    }
                    with self.usage_log_path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                except OSError:
                    pass

    def _on_rate_limit(self) -> None:
        with self._usage_lock:
            self.usage.rate_limits += 1

    def request_json(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        request_type: str,
        validator: Callable[[Any], Any],
        max_tokens: int | None = None,
        temperature: float | None = None,
        failure_artifact_path: Path | None = None,
    ) -> Any:
        """Send a chat completion request, repair/validate JSON, and retry cleanly on schema errors."""
        conv = list(messages)
        last_error = "No response received"
        last_raw = ""
        use_json_mode = self.json_mode

        for attempt in range(self.retries + 1):
            payload: dict[str, Any] = {"model": model, "messages": conv}
            if use_json_mode:
                payload["response_format"] = {"type": "json_object"}
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            if temperature is not None:
                payload["temperature"] = temperature

            req_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            response = self.pool.post(
                self.url,
                payload,
                timeout=(20, self.timeout),
                on_rate_limit=self._on_rate_limit,
            )
            with response:
                if not response.ok:
                    # Graceful fallback if a gateway rejects response_format=json_object
                    if response.status_code == 400 and use_json_mode:
                        LOG.warning("Provider rejected response_format=json_object (HTTP 400); retrying without it")
                        use_json_mode = False
                        continue
                    raise ProviderError(
                        f"Provider returned HTTP {response.status_code} for {request_type} "
                        "(check model name, quota, and payload compatibility)"
                    )

                data = response.json()
                self._record_usage(request_type, model, data, req_bytes, attempt, response.status_code)

                try:
                    choice = data["choices"][0]
                    finish = choice.get("finish_reason")
                    if finish not in {"stop", None, "length", "MAX_TOKENS"}:
                        raise ValueError(f"Response refused or aborted (finish_reason={finish!r})")
                    raw = extract_provider_text(choice["message"].get("content"))
                    last_raw = raw
                    parsed = parse_json_lenient(raw)
                    return validator(parsed)
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    LOG.warning("%s validation failed (attempt %d/%d): %s", request_type, attempt + 1, self.retries + 1, last_error)
                    if attempt < self.retries:
                        # Append concise correction turn without duplicating previous failed turns
                        correction = (
                            f"Your previous JSON failed validation ({last_error[:300]}). "
                            "Return ONLY one complete, valid JSON object matching the exact schema with all required indices."
                        )
                        if len(conv) == len(messages):
                            conv.append({"role": "user", "content": correction})
                        else:
                            conv[-1] = {"role": "user", "content": correction}

        if failure_artifact_path is not None and last_raw:
            try:
                failure_artifact_path.parent.mkdir(parents=True, exist_ok=True)
                failure_artifact_path.write_text(
                    json.dumps(
                        {"request_type": request_type, "model": model, "error": last_error, "raw_response": last_raw},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            except OSError:
                pass
        raise ProviderError(f"{request_type} failed after {self.retries + 1} attempts: {last_error}")
