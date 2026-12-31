"""Configuration loading, API credential management, and episode path routing."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values, set_key, unset_key

EPISODE_NAME_RE = re.compile(r"^(?P<show_name>.+?)\s+Ep\s*(?P<ep_num>\d+)(?=\D|$)", re.IGNORECASE)
EPISODE_UNDERSCORE_RE = re.compile(r"^(?P<show_name>.+?)_Ep_?\s*(?P<ep_num>\d+)(?=\D|$)", re.IGNORECASE)
EPISODE_SXEX_RE = re.compile(r"^(?P<show_name>.+?)[.\s_-]+S(?P<season>\d{1,2})E(?P<ep_num>\d{1,3})(?=\D|$)", re.IGNORECASE)

RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def parse_api_keys(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Parse and deduplicate API keys while preserving order."""
    if value is None:
        return []
    raw_items = value.split(",") if isinstance(value, str) else list(value)
    keys: list[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            raise ValueError("API keys must be strings")
        key = item.strip()
        if not key:
            continue
        if any(ch.isspace() or ord(ch) < 32 for ch in key) or "," in key:
            raise ValueError("API keys cannot contain whitespace, control characters, or commas")
        if key not in keys:
            keys.append(key)
    return keys


def validate_base_url(base_url: str) -> str:
    """Validate an OpenAI-compatible HTTP(S) base URL."""
    cleaned = (base_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError(f"Invalid API base URL: {base_url!r}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("API base URL must not contain embedded credentials, query strings, or fragments")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Remote API endpoints must use HTTPS")
    return cleaned


def slugify(value: str) -> str:
    """Create a filesystem-safe show slug."""
    cleaned = re.sub(r"[^\w-]+", "_", (value or "").strip(), flags=re.UNICODE).strip("_")
    if not cleaned or cleaned.upper() in RESERVED_WINDOWS_NAMES:
        raise ValueError(f"Invalid identifier for filesystem path: {value!r}")
    return cleaned


def parse_episode_filename(path: Path | str) -> dict[str, str | int] | None:
    """Extract show name and episode number from common episode filename patterns."""
    stem = Path(path).stem
    for pattern in (EPISODE_NAME_RE, EPISODE_UNDERSCORE_RE, EPISODE_SXEX_RE):
        match = pattern.match(stem)
        if match:
            raw_show = match.group("show_name").replace("_", " ").replace(".", " ").strip(" -_")
            if not raw_show or raw_show.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', raw_show):
                raise ValueError(f"Invalid show name in episode filename: {stem!r}")
            if raw_show.upper() in RESERVED_WINDOWS_NAMES:
                raise ValueError(f"Reserved show name in episode filename: {raw_show!r}")
            result: dict[str, str | int] = {
                "show_name": raw_show,
                "ep_num": int(match.group("ep_num")),
            }
            if "season" in match.groupdict() and match.group("season"):
                result["season"] = int(match.group("season"))
            return result
    return None


def _parse_optional_float(value: str | None) -> float | None:
    if value is None or not str(value).strip():
        return None
    try:
        parsed = float(value)
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


@dataclass
class ProviderConfig:
    """Resolved LLM provider configuration."""

    base_url: str
    api_keys: list[str]
    model: str
    pass0_model: str
    input_price_per_m: float | None = None
    cached_input_price_per_m: float | None = None
    output_price_per_m: float | None = None


def load_provider_config(
    config_path: Path | None = None,
    base_url: str | None = None,
    model: str | None = None,
    pass0_model: str | None = None,
    api_keys: list[str] | None = None,
) -> ProviderConfig:
    """Resolve provider settings from CLI args > process env > config file."""
    saved: dict[str, str | None] = {}
    if config_path and Path(config_path).exists():
        saved = dict(dotenv_values(config_path))
    merged = {**saved, **os.environ}

    resolved_url = base_url or merged.get("LLM_BASE_URL") or merged.get("OPENAI_BASE_URL") or ""
    if not resolved_url:
        raise ValueError("Missing LLM_BASE_URL; configure api_config.env or pass --base-url")
    resolved_url = validate_base_url(resolved_url)

    if api_keys is not None:
        resolved_keys = parse_api_keys(api_keys)
    else:
        env_keys = os.getenv("LLM_API_KEYS") or os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
        file_keys = saved.get("LLM_API_KEYS") or saved.get("LLM_API_KEY") or saved.get("OPENAI_API_KEY")
        resolved_keys = parse_api_keys(env_keys or file_keys)
    if not resolved_keys:
        raise ValueError("Missing LLM_API_KEYS; configure api_config.env or set LLM_API_KEYS")

    resolved_model = (model or merged.get("LLM_MODEL") or "").strip()
    if not resolved_model:
        raise ValueError("Missing LLM_MODEL; configure api_config.env or pass --model")

    resolved_pass0 = (pass0_model or merged.get("LLM_PASS0_MODEL") or resolved_model).strip()

    return ProviderConfig(
        base_url=resolved_url,
        api_keys=resolved_keys,
        model=resolved_model,
        pass0_model=resolved_pass0,
        input_price_per_m=_parse_optional_float(merged.get("LLM_INPUT_PRICE_PER_M")),
        cached_input_price_per_m=_parse_optional_float(merged.get("LLM_CACHED_INPUT_PRICE_PER_M")),
        output_price_per_m=_parse_optional_float(merged.get("LLM_OUTPUT_PRICE_PER_M")),
    )


def mask_api_key(key: str) -> str:
    """Return a non-sensitive display preview of an API key (never exposes the secret)."""
    cleaned = (key or "").strip()
    if len(cleaned) <= 8:
        return "••••"
    return f"{cleaned[:3]}••••{cleaned[-4:]}"


def read_provider_summary(config_path: Path | None = None) -> dict[str, object]:
    """Read safe, redacted provider configuration status for UI display."""
    saved: dict[str, str | None] = {}
    if config_path and Path(config_path).exists():
        saved = dict(dotenv_values(config_path))
    merged = {**saved, **os.environ}
    env_keys = os.getenv("LLM_API_KEYS") or os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    file_keys = saved.get("LLM_API_KEYS") or saved.get("LLM_API_KEY") or saved.get("OPENAI_API_KEY")
    try:
        keys = parse_api_keys(env_keys or file_keys)
    except ValueError:
        keys = []
    base_url = (merged.get("LLM_BASE_URL") or merged.get("OPENAI_BASE_URL") or "").strip()
    model = (merged.get("LLM_MODEL") or "").strip()
    pass0_model = (merged.get("LLM_PASS0_MODEL") or "").strip()
    return {
        "configured": bool(base_url and keys and model),
        "base_url": base_url,
        "model": model,
        "pass0_model": pass0_model,
        "key_count": len(keys),
        "key_previews": [mask_api_key(k) for k in keys],
        "input_price_per_m": _parse_optional_float(merged.get("LLM_INPUT_PRICE_PER_M")),
        "cached_input_price_per_m": _parse_optional_float(merged.get("LLM_CACHED_INPUT_PRICE_PER_M")),
        "output_price_per_m": _parse_optional_float(merged.get("LLM_OUTPUT_PRICE_PER_M")),
        "config_path": str(config_path) if config_path else "",
    }


def save_provider_config(
    path: Path,
    base_url: str,
    keys: list[str] | None,
    model: str,
    pass0_model: str | None = None,
    *,
    input_price_per_m: float | None = None,
    cached_input_price_per_m: float | None = None,
    output_price_per_m: float | None = None,
    update_pricing: bool = False,
) -> None:
    """Atomically persist API configuration without touching unrelated keys."""
    validated_url = validate_base_url(base_url)
    path = Path(path)
    existing_saved: dict[str, str | None] = dict(dotenv_values(path)) if path.exists() else {}

    if keys is None or not keys:
        existing_raw = (
            existing_saved.get("LLM_API_KEYS")
            or existing_saved.get("LLM_API_KEY")
            or existing_saved.get("OPENAI_API_KEY")
            or os.getenv("LLM_API_KEYS")
            or os.getenv("LLM_API_KEY")
            or os.getenv("OPENAI_API_KEY")
        )
        cleaned_keys = parse_api_keys(existing_raw)
    else:
        cleaned_keys = parse_api_keys(keys)
    if not cleaned_keys:
        raise ValueError("At least one API key is required")

    cleaned_model = (model or "").strip()
    if not cleaned_model or any(ch in cleaned_model for ch in "\r\n\x00"):
        raise ValueError("LLM model must be nonempty single-line text")

    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("", encoding="utf-8")

    set_key(str(path), "LLM_BASE_URL", validated_url, quote_mode="always")
    set_key(str(path), "LLM_API_KEYS", ",".join(cleaned_keys), quote_mode="always")
    set_key(str(path), "LLM_MODEL", cleaned_model, quote_mode="always")
    if pass0_model is not None:
        if pass0_model.strip():
            set_key(str(path), "LLM_PASS0_MODEL", pass0_model.strip(), quote_mode="always")
        elif "LLM_PASS0_MODEL" in existing_saved:
            unset_key(str(path), "LLM_PASS0_MODEL")

    if update_pricing:
        for env_name, val in (
            ("LLM_INPUT_PRICE_PER_M", input_price_per_m),
            ("LLM_CACHED_INPUT_PRICE_PER_M", cached_input_price_per_m),
            ("LLM_OUTPUT_PRICE_PER_M", output_price_per_m),
        ):
            if val is not None and val >= 0:
                set_key(str(path), env_name, str(val), quote_mode="always")
            elif env_name in existing_saved:
                unset_key(str(path), env_name)
