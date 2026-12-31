"""Local FastAPI web workbench backend for subtranslate."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import __version__
from .cache import RunLock
from .client import KeyPoolManager, LLMClient, fast_preflight_keys
from .config import (
    load_provider_config,
    parse_api_keys,
    parse_episode_filename,
    read_provider_summary,
    save_provider_config,
    slugify,
)
from .language_rules import clean_translation, infer_script_language
from .media import OptionalMediaHook
from .models import Cue, GlossaryEntry, RelationshipEntry, TranslationResult
from .pipeline import PipelineOptions, run_episode_pipeline
from .show_vault import ShowVault, migrate_legacy_show
from .subtitles import export_subtitles, parse_subtitles, subtitle_format

LOG = logging.getLogger("subtranslate.web")


def _resolve_static_dir() -> Path:
    here = Path(__file__).resolve().parent / "static"
    if here.is_dir():
        return here
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        for candidate in (Path(meipass) / "subtranslate" / "static", Path(meipass) / "static"):
            if candidate.is_dir():
                return candidate
    return here


STATIC_DIR = _resolve_static_dir()
SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa"}
MAX_UPLOAD_CHARS = 15_000_000


@dataclass
class WebSettings:
    """Resolved workspace directories for the local web workbench."""

    config_path: Path = Path("api_config.env")
    shows_dir: Path = Path("shows")
    output_dir: Path = Path("output")
    cache_path: Path = Path(".cache/translation_cache.json")
    mode: str = "workspace"  # workspace | portable | installed

    def __post_init__(self) -> None:
        self.config_path = Path(self.config_path)
        self.shows_dir = Path(self.shows_dir)
        self.output_dir = Path(self.output_dir)
        self.cache_path = Path(self.cache_path)

    @property
    def usage_log_path(self) -> Path:
        return self.cache_path.parent / "usage.jsonl"

    @property
    def uploads_dir(self) -> Path:
        return self.cache_path.parent / "ui_uploads"


@dataclass
class JobRecord:
    """Thread-safe live translation job state."""

    job_id: str
    series_slug: str
    display_name: str
    episode_label: str
    subtitle_name: str
    subtitle_path: Path
    output_path: Path
    target_language: str
    source_language: str
    formats: list[str]
    strip_burmese_punctuation: bool = True
    pass0_only: bool = False
    status: str = "queued"  # queued | running | completed | failed | cancelled
    phase: str = "Queued"
    done_cues: int = 0
    total_cues: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    report: dict[str, Any] | None = None
    outputs: list[str] = field(default_factory=list)
    glossary_readable_path: str | None = None
    cues: list[Cue] = field(default_factory=list)
    results: dict[int, TranslationResult] = field(default_factory=dict)
    version: int = 1
    _pool: KeyPoolManager | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            elapsed = None
            if self.started_at is not None:
                end = self.finished_at or time.time()
                elapsed = round(max(0.0, end - self.started_at), 2)
            return {
                "job_id": self.job_id,
                "series_slug": self.series_slug,
                "display_name": self.display_name,
                "episode_label": self.episode_label,
                "subtitle_name": self.subtitle_name,
                "output_path": str(self.output_path),
                "target_language": self.target_language,
                "source_language": self.source_language,
                "formats": list(self.formats),
                "pass0_only": self.pass0_only,
                "status": self.status,
                "phase": self.phase,
                "done_cues": self.done_cues,
                "total_cues": self.total_cues,
                "translated_count": len(self.results),
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "elapsed_seconds": elapsed,
                "error": self.error,
                "report": self.report,
                "outputs": list(self.outputs),
                "glossary_readable_path": self.glossary_readable_path,
                "version": self.version,
            }

    def update(self, **kwargs: Any) -> None:
        with self._lock:
            for k, v in kwargs.items():
                setattr(self, k, v)
            self.version += 1

    def cancel(self) -> bool:
        with self._lock:
            if self.status not in {"queued", "running"}:
                return False
            self.phase = "Cancelling"
            pool = self._pool
            self.version += 1
        if pool is not None:
            pool.cancel()
        return True


class ConfigUpdatePayload(BaseModel):
    base_url: str
    model: str
    pass0_model: str | None = ""
    api_keys: str | None = None
    input_price_per_m: float | None = None
    cached_input_price_per_m: float | None = None
    output_price_per_m: float | None = None


class ShowCreatePayload(BaseModel):
    series_name: str
    display_name: str = ""
    source_language: str = ""
    target_language: str = "Burmese"
    name_style: str = "transliterate"
    era_setting: str = ""
    tone_style: str = ""
    synopsis: str = ""
    genre: list[str] = Field(default_factory=list)
    burmese_strip_punctuation: bool = True
    custom_instructions: list[str] = Field(default_factory=list)


class ShowProfileUpdatePayload(BaseModel):
    display_name: str | None = None
    source_language: str | None = None
    target_language: str | None = None
    name_style: str | None = None
    era_setting: str | None = None
    tone_style: str | None = None
    synopsis: str | None = None
    genre: list[str] | None = None
    burmese_strip_punctuation: bool | None = None
    custom_instructions: list[str] | None = None


class GlossaryEntryPayload(BaseModel):
    original_canonical: str | None = None
    canonical: str
    target: str
    category: str = "character"
    aliases: list[str] = Field(default_factory=list)
    never_use: list[str] = Field(default_factory=list)
    notes: str = ""
    locked: bool = True
    gender: str = ""
    self_pronoun: str = ""
    polite_particle: str = ""


class RelationshipPayload(BaseModel):
    original_source: str | None = None
    original_target: str | None = None
    source: str
    target: str
    relation: str
    authority: str = "Unknown"
    speaker_pronoun: str = ""
    listener_address: str = ""
    polite_particle: str = ""
    forbid_informal: bool | None = None
    forbidden_pronouns: list[str] = Field(default_factory=list)
    speech_note: str = ""
    locked: bool = True


class SubtitleInspectPayload(BaseModel):
    filename: str | None = None
    content: str | None = None
    path: str | None = None


class JobCreatePayload(BaseModel):
    subtitle_filename: str | None = None
    subtitle_content: str | None = None
    subtitle_path: str | None = None
    secondary_filename: str | None = None
    secondary_content: str | None = None
    secondary_path: str | None = None
    video_path: str | None = None
    series: str | None = None
    target_language: str = "Burmese"
    source_language: str = ""
    name_style: str | None = None
    video_mode: str = "storyboard"
    storyboard_tiles: int = 6
    batch_size: int = 30
    concurrency: int = 4
    limit: int | None = None
    pass0_only: bool = False
    run_pass0: bool = True
    run_repair: bool = True
    force: bool = False
    track_speakers: bool = True
    formats: list[str] = Field(default_factory=lambda: ["srt", "vtt"])
    keep_burmese_punctuation: bool = False
    custom_instructions: list[str] | None = None
    model: str | None = None
    pass0_model: str | None = None
    no_preflight: bool = False


class CueEditPayload(BaseModel):
    translation: str
    speaker: str | None = None
    listener: str | None = None


class MigratePayload(BaseModel):
    legacy_show_dir: str
    legacy_output_dir: str | None = None


class DialogPickPayload(BaseModel):
    kind: str = "subtitle"  # subtitle | video | directory


def _open_native_dialog(kind: str) -> str | None:
    """Open an OS file/folder picker on the local desktop host (tkinter fallback)."""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:
        return None
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        if kind == "directory":
            chosen = filedialog.askdirectory(title="Select folder")
        elif kind == "video":
            chosen = filedialog.askopenfilename(
                title="Select video file",
                filetypes=[
                    ("Video files", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts"),
                    ("All files", "*.*"),
                ],
            )
        else:
            chosen = filedialog.askopenfilename(
                title="Select subtitle file",
                filetypes=[
                    ("Subtitle files", "*.srt *.vtt *.ass *.ssa"),
                    ("All files", "*.*"),
                ],
            )
        return str(chosen).strip() or None
    finally:
        root.destroy()


def _safe_filename(raw_name: str, default_name: str = "episode.srt") -> str:
    base = Path(raw_name or default_name).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
    if not cleaned:
        cleaned = default_name
    ext = Path(cleaned).suffix.casefold()
    if ext not in SUBTITLE_EXTS:
        raise ValueError(f"Unsupported subtitle extension '{ext or '(none)'}'. Use .srt, .vtt, .ass, or .ssa")
    return cleaned


def _list_shows(shows_dir: Path) -> list[dict[str, Any]]:
    if not shows_dir.exists():
        return []
    items: list[dict[str, Any]] = []
    for child in sorted(shows_dir.iterdir(), key=lambda p: p.name.casefold()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if not ((child / "profile.json").exists() or (child / "glossary.json").exists()):
            continue
        try:
            vault = ShowVault(child, series_name=child.name)
            items.append(
                {
                    "series_name": vault.profile.series_name,
                    "display_name": vault.profile.display_name,
                    "source_language": vault.profile.source_language,
                    "target_language": vault.profile.target_language,
                    "name_style": vault.profile.name_style,
                    "era_setting": vault.profile.era_setting,
                    "entries_count": len(vault.glossary.entries),
                    "relationships_count": len(vault.glossary.relationships),
                    "rules_count": len(vault.profile.custom_instructions),
                }
            )
        except Exception as exc:
            LOG.warning("Skipping invalid show folder %s: %s", child, exc)
    return items


def _resolve_vault(shows_dir: Path, series: str) -> ShowVault:
    slug = slugify(series)
    return ShowVault(shows_dir / slug, series_name=slug)


def _compute_usage_report(settings: WebSettings) -> dict[str, Any]:
    summary = read_provider_summary(settings.config_path)
    in_price = summary.get("input_price_per_m")
    cached_price = summary.get("cached_input_price_per_m")
    out_price = summary.get("output_price_per_m")

    records: list[dict[str, Any]] = []
    if settings.usage_log_path.exists():
        for line in settings.usage_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict):
                    records.append(rec)
            except ValueError:
                continue

    totals = {
        "calls": 0,
        "pass0_calls": 0,
        "worker_calls": 0,
        "repair_calls": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cache_hit_rate": 0.0,
        "estimated_cost_usd": None,
        "estimated_savings_usd": None,
    }

    by_day: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}

    for rec in records:
        pt = int(rec.get("prompt_tokens") or 0)
        ct = int(rec.get("completion_tokens") or 0)
        cached = int(rec.get("cached_tokens") or 0)
        rtype = str(rec.get("type") or "worker")
        model = str(rec.get("model") or "unknown")
        day = str(rec.get("ts") or "")[:10] or "unknown"

        totals["calls"] += 1
        if rtype == "pass0":
            totals["pass0_calls"] += 1
        elif rtype == "repair":
            totals["repair_calls"] += 1
        else:
            totals["worker_calls"] += 1
        totals["prompt_tokens"] += pt
        totals["cached_tokens"] += cached
        totals["completion_tokens"] += ct

        day_bucket = by_day.setdefault(
            day,
            {"day": day, "calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0},
        )
        day_bucket["calls"] += 1
        day_bucket["prompt_tokens"] += pt
        day_bucket["cached_tokens"] += cached
        day_bucket["completion_tokens"] += ct

        model_bucket = by_model.setdefault(
            model,
            {"model": model, "calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0},
        )
        model_bucket["calls"] += 1
        model_bucket["prompt_tokens"] += pt
        model_bucket["cached_tokens"] += cached
        model_bucket["completion_tokens"] += ct

    totals["total_tokens"] = totals["prompt_tokens"] + totals["completion_tokens"]
    if totals["prompt_tokens"] > 0:
        totals["cache_hit_rate"] = round(totals["cached_tokens"] / totals["prompt_tokens"], 4)

    if isinstance(in_price, (int, float)) and isinstance(out_price, (int, float)):
        eff_cached = cached_price if isinstance(cached_price, (int, float)) else in_price
        uncached = max(0, totals["prompt_tokens"] - totals["cached_tokens"])
        cost = (
            (uncached / 1_000_000.0) * in_price
            + (totals["cached_tokens"] / 1_000_000.0) * eff_cached
            + (totals["completion_tokens"] / 1_000_000.0) * out_price
        )
        full_cost = (totals["prompt_tokens"] / 1_000_000.0) * in_price + (totals["completion_tokens"] / 1_000_000.0) * out_price
        totals["estimated_cost_usd"] = round(cost, 5)
        totals["estimated_savings_usd"] = round(max(0.0, full_cost - cost), 5)

    series_daily = [by_day[k] for k in sorted(by_day.keys())[-14:]]
    models_list = sorted(by_model.values(), key=lambda m: m["prompt_tokens"] + m["completion_tokens"], reverse=True)
    recent_calls = list(reversed(records[-40:]))

    return {
        "totals": totals,
        "daily": series_daily,
        "models": models_list,
        "recent_calls": recent_calls,
    }


def create_app(
    settings: WebSettings | None = None,
    *,
    client_factory: Callable[..., LLMClient] | None = None,
) -> FastAPI:
    """Build the FastAPI application for the local subtranslate workbench."""
    cfg = settings or WebSettings()
    app = FastAPI(title="subtranslate", version=__version__, docs_url="/api/docs", redoc_url=None)
    jobs: dict[str, JobRecord] = {}
    app.state.jobs = jobs
    jobs_lock = threading.Lock()

    def _get_job(job_id: str) -> JobRecord:
        with jobs_lock:
            job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return job

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=500, detail="UI assets missing from static/")
        return HTMLResponse(
            content=index_path.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/static/{asset_name}")
    def serve_static(asset_name: str) -> FileResponse:
        if "/" in asset_name or "\\" in asset_name or ".." in asset_name:
            raise HTTPException(status_code=400, detail="Invalid asset path")
        target = (STATIC_DIR / asset_name).resolve()
        if target.parent != STATIC_DIR.resolve() or not target.is_file():
            raise HTTPException(status_code=404, detail="Asset not found")
        return FileResponse(target, headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "mode": cfg.mode,
            "shows_dir": str(cfg.shows_dir),
            "output_dir": str(cfg.output_dir),
            "config_path": str(cfg.config_path),
        }

    @app.post("/api/dialog/pick")
    def api_dialog_pick(payload: DialogPickPayload) -> dict[str, Any]:
        chosen = _open_native_dialog(payload.kind)
        return {"path": chosen}

    @app.post("/api/open-path")
    def api_open_path(payload: dict[str, str]) -> dict[str, Any]:
        raw = str(payload.get("path") or "").strip()
        if not raw:
            raise HTTPException(status_code=400, detail="Missing path")
        target = Path(raw).expanduser().resolve()
        if not target.exists():
            raise HTTPException(status_code=404, detail="Path does not exist")
        folder = target if target.is_dir() else target.parent
        import os
        import subprocess
        import sys

        try:
            if sys.platform.startswith("win"):
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not open folder: {exc}") from exc
        return {"opened": str(folder)}

    # ------------------------------------------------------------------
    # Provider Config (never exposes raw API keys)
    # ------------------------------------------------------------------
    @app.get("/api/config")
    def api_get_config() -> dict[str, Any]:
        return read_provider_summary(cfg.config_path)

    @app.put("/api/config")
    def api_put_config(payload: ConfigUpdatePayload) -> dict[str, Any]:
        try:
            keys = parse_api_keys(payload.api_keys) if (payload.api_keys and payload.api_keys.strip()) else None
            save_provider_config(
                cfg.config_path,
                payload.base_url,
                keys,
                payload.model,
                pass0_model=payload.pass0_model if payload.pass0_model is not None else "",
                input_price_per_m=payload.input_price_per_m,
                cached_input_price_per_m=payload.cached_input_price_per_m,
                output_price_per_m=payload.output_price_per_m,
                update_pricing=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return read_provider_summary(cfg.config_path)

    # ------------------------------------------------------------------
    # Shows, Profiles, Glossary & Pronouns
    # ------------------------------------------------------------------
    @app.get("/api/shows")
    def api_list_shows() -> dict[str, Any]:
        return {"shows": _list_shows(cfg.shows_dir)}

    @app.post("/api/shows")
    def api_create_show(payload: ShowCreatePayload) -> dict[str, Any]:
        try:
            slug = slugify(payload.series_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        vault = ShowVault(cfg.shows_dir / slug, series_name=slug)
        vault.profile.display_name = payload.display_name.strip() or payload.series_name.strip()
        vault.profile.source_language = payload.source_language.strip()
        vault.profile.target_language = payload.target_language.strip() or "Burmese"
        if payload.name_style in {"transliterate", "english", "keep_original", "custom"}:
            vault.profile.name_style = payload.name_style
        vault.profile.era_setting = payload.era_setting.strip()
        vault.profile.tone_style = payload.tone_style.strip()
        vault.profile.synopsis = payload.synopsis.strip()
        vault.profile.genre = [g.strip() for g in payload.genre if g.strip()]
        vault.profile.burmese_strip_punctuation = bool(payload.burmese_strip_punctuation)
        vault.profile.custom_instructions = [r.strip() for r in payload.custom_instructions if r.strip()]
        vault.save_profile()
        vault.save_glossary()
        return {"profile": vault.profile.to_dict(), "glossary": vault.glossary.to_dict()}

    @app.get("/api/shows/{series}")
    def api_get_show(series: str) -> dict[str, Any]:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "profile": vault.profile.to_dict(),
            "glossary": vault.glossary.to_dict(),
        }

    @app.put("/api/shows/{series}/profile")
    def api_update_profile(series: str, payload: ShowProfileUpdatePayload) -> dict[str, Any]:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
            if payload.display_name is not None:
                vault.profile.display_name = payload.display_name.strip() or vault.profile.series_name
            if payload.source_language is not None:
                vault.profile.source_language = payload.source_language.strip()
            if payload.target_language is not None:
                vault.profile.target_language = payload.target_language.strip() or "Burmese"
            if payload.name_style is not None:
                if payload.name_style not in {"transliterate", "english", "keep_original", "custom"}:
                    raise ValueError(f"Invalid name_style: {payload.name_style}")
                vault.profile.name_style = payload.name_style
            if payload.era_setting is not None:
                vault.profile.era_setting = payload.era_setting.strip()
            if payload.tone_style is not None:
                vault.profile.tone_style = payload.tone_style.strip()
            if payload.synopsis is not None:
                vault.profile.synopsis = payload.synopsis.strip()
            if payload.genre is not None:
                vault.profile.genre = [g.strip() for g in payload.genre if g.strip()]
            if payload.burmese_strip_punctuation is not None:
                vault.profile.burmese_strip_punctuation = bool(payload.burmese_strip_punctuation)
            if payload.custom_instructions is not None:
                vault.profile.custom_instructions = [r.strip() for r in payload.custom_instructions if r.strip()]
            vault.save_profile()
            vault.save_glossary()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"profile": vault.profile.to_dict()}

    @app.put("/api/shows/{series}/glossary/entry")
    def api_upsert_glossary_entry(series: str, payload: GlossaryEntryPayload) -> dict[str, Any]:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
            if payload.original_canonical and payload.original_canonical.casefold() != payload.canonical.strip().casefold():
                vault.glossary.entries = [
                    e for e in vault.glossary.entries
                    if e.canonical.casefold() != payload.original_canonical.casefold()
                ]
            entry = GlossaryEntry.from_dict(payload.model_dump())
            saved, action = vault.glossary.upsert_entry(entry, overwrite_locked=True)
            # Ensure explicit edits to aliases/never_use/notes/gender/pronouns replace cleanly
            saved.canonical = entry.canonical
            saved.target = entry.target
            saved.category = entry.category
            saved.aliases = list(entry.aliases)
            saved.never_use = list(entry.never_use)
            saved.notes = entry.notes
            saved.locked = entry.locked
            saved.gender = entry.gender
            saved.self_pronoun = entry.self_pronoun
            saved.polite_particle = entry.polite_particle
            vault.save_glossary()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"action": action, "entry": saved.to_dict(), "glossary": vault.glossary.to_dict()}

    @app.delete("/api/shows/{series}/glossary/entry/{canonical:path}")
    def api_delete_glossary_entry(series: str, canonical: str) -> dict[str, Any]:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        before = len(vault.glossary.entries)
        vault.glossary.entries = [
            e for e in vault.glossary.entries if e.canonical.casefold() != canonical.casefold()
        ]
        if len(vault.glossary.entries) == before:
            raise HTTPException(status_code=404, detail=f"Glossary entry not found: {canonical}")
        vault.save_glossary()
        return {"deleted": canonical, "glossary": vault.glossary.to_dict()}

    @app.put("/api/shows/{series}/glossary/relationship")
    def api_upsert_relationship(series: str, payload: RelationshipPayload) -> dict[str, Any]:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
            if payload.original_source and payload.original_target:
                if (
                    payload.original_source.casefold() != payload.source.strip().casefold()
                    or payload.original_target.casefold() != payload.target.strip().casefold()
                ):
                    vault.glossary.relationships = [
                        r for r in vault.glossary.relationships
                        if not (
                            r.source.casefold() == payload.original_source.casefold()
                            and r.target.casefold() == payload.original_target.casefold()
                        )
                    ]
            raw_dict = payload.model_dump(exclude_none=True)
            rel = RelationshipEntry.from_dict(raw_dict)
            # Replace exact match so clearing optional pronoun fields works cleanly
            replaced = False
            for idx, existing in enumerate(vault.glossary.relationships):
                if (
                    existing.source.casefold() == rel.source.casefold()
                    and existing.target.casefold() == rel.target.casefold()
                ):
                    vault.glossary.relationships[idx] = rel
                    replaced = True
                    break
            if not replaced:
                vault.glossary.relationships.append(rel)
            vault.save_glossary()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"relationship": rel.to_dict(), "glossary": vault.glossary.to_dict()}

    @app.delete("/api/shows/{series}/glossary/relationship")
    def api_delete_relationship(
        series: str,
        source: str = Query(...),
        target: str = Query(...),
    ) -> dict[str, Any]:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        before = len(vault.glossary.relationships)
        vault.glossary.relationships = [
            r for r in vault.glossary.relationships
            if not (r.source.casefold() == source.casefold() and r.target.casefold() == target.casefold())
        ]
        if len(vault.glossary.relationships) == before:
            raise HTTPException(status_code=404, detail=f"Relationship not found: {source} -> {target}")
        vault.save_glossary()
        return {"deleted": f"{source} -> {target}", "glossary": vault.glossary.to_dict()}

    @app.get("/api/shows/{series}/glossary/export")
    def api_export_glossary(series: str) -> PlainTextResponse:
        try:
            vault = _resolve_vault(cfg.shows_dir, series)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        export_path = cfg.cache_path.parent / f"_export_{vault.profile.series_name}.txt"
        vault.glossary.export_readable(export_path)
        text = export_path.read_text(encoding="utf-8")
        export_path.unlink(missing_ok=True)
        return PlainTextResponse(
            content=text,
            headers={"Content-Disposition": f'attachment; filename="glossary_{vault.profile.series_name}.txt"'},
        )

    # ------------------------------------------------------------------
    # Subtitle Inspection (pre-run spotting sheet preview)
    # ------------------------------------------------------------------
    @app.post("/api/subtitles/inspect")
    def api_inspect_subtitle(payload: SubtitleInspectPayload) -> dict[str, Any]:
        tmp_file: Path | None = None
        try:
            if payload.content is not None:
                if len(payload.content) > MAX_UPLOAD_CHARS:
                    raise ValueError("Subtitle file exceeds 15 MB text limit")
                safe_name = _safe_filename(payload.filename or "episode.srt")
                tmp_dir = cfg.uploads_dir / "_inspect"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                tmp_file = tmp_dir / f"{uuid.uuid4().hex}_{safe_name}"
                tmp_file.write_text(payload.content, encoding="utf-8")
                target_path = tmp_file
                display_file = safe_name
            elif payload.path:
                target_path = Path(payload.path).expanduser().resolve()
                if not target_path.is_file():
                    raise FileNotFoundError(f"Subtitle file not found: {target_path}")
                display_file = target_path.name
            else:
                raise ValueError("Provide either subtitle content or a local subtitle path")

            cues = parse_subtitles(target_path)
            ep_info = parse_episode_filename(display_file)
            inferred_lang = infer_script_language([c.text for c in cues])
            detected_show = str(ep_info["show_name"]) if ep_info else Path(display_file).stem
            detected_slug = slugify(detected_show)
            detected_ep = f"Ep {ep_info['ep_num']}" if ep_info else Path(display_file).stem
            return {
                "filename": display_file,
                "format": subtitle_format(target_path),
                "cue_count": len(cues),
                "detected_show": detected_show,
                "detected_slug": detected_slug,
                "detected_episode": detected_ep,
                "inferred_source_lang": inferred_lang,
                "duration_ms": cues[-1].end_ms if cues else 0,
                "cues": [
                    {
                        "index": c.index,
                        "timing": c.timing,
                        "start_ms": c.start_ms,
                        "end_ms": c.end_ms,
                        "source": c.text,
                    }
                    for c in cues
                ],
            }
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if tmp_file is not None:
                tmp_file.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Translation Jobs + Live SSE + Cue Spotting Sheet Editing
    # ------------------------------------------------------------------
    @app.get("/api/jobs")
    def api_list_jobs() -> dict[str, Any]:
        with jobs_lock:
            ordered = sorted(jobs.values(), key=lambda j: j.created_at, reverse=True)
        return {"jobs": [j.snapshot() for j in ordered[:30]]}

    @app.post("/api/jobs")
    def api_create_job(payload: JobCreatePayload) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        job_dir = cfg.uploads_dir / job_id

        try:
            # Resolve primary subtitle
            if payload.subtitle_content is not None:
                if len(payload.subtitle_content) > MAX_UPLOAD_CHARS:
                    raise ValueError("Subtitle file exceeds 15 MB limit")
                safe_name = _safe_filename(payload.subtitle_filename or "episode.srt")
                job_dir.mkdir(parents=True, exist_ok=True)
                subtitle_path = (job_dir / safe_name).resolve()
                subtitle_path.write_text(payload.subtitle_content, encoding="utf-8")
            elif payload.subtitle_path:
                subtitle_path = Path(payload.subtitle_path).expanduser().resolve()
                if not subtitle_path.is_file():
                    raise FileNotFoundError(f"Subtitle file not found: {subtitle_path}")
                subtitle_format(subtitle_path)
            else:
                raise ValueError("Choose a subtitle file or enter a local subtitle path")

            # Optional secondary subtitle
            secondary_path: Path | None = None
            if payload.secondary_content is not None and payload.secondary_content.strip():
                safe_sec = _safe_filename(payload.secondary_filename or "secondary.srt")
                job_dir.mkdir(parents=True, exist_ok=True)
                secondary_path = (job_dir / f"sec_{safe_sec}").resolve()
                secondary_path.write_text(payload.secondary_content, encoding="utf-8")
            elif payload.secondary_path and payload.secondary_path.strip():
                secondary_path = Path(payload.secondary_path).expanduser().resolve()
                if not secondary_path.is_file():
                    raise FileNotFoundError(f"Secondary subtitle not found: {secondary_path}")

            # Optional local video path
            video_path: Path | None = None
            if payload.video_path and payload.video_path.strip():
                video_path = Path(payload.video_path).expanduser().resolve()
                if not video_path.is_file():
                    raise FileNotFoundError(f"Video file not found: {video_path}")

            # Parse cues up front so UI immediately gets accurate count & timing
            all_cues = parse_subtitles(subtitle_path)
            active_cues = all_cues[: payload.limit] if (payload.limit and payload.limit > 0) else all_cues

            ep_info = parse_episode_filename(subtitle_path)
            display_name = str(ep_info["show_name"]) if ep_info else (payload.series or subtitle_path.stem)
            series_slug = slugify(payload.series) if (payload.series and payload.series.strip()) else slugify(display_name)
            ep_num = ep_info["ep_num"] if ep_info else None
            ep_label = f"Ep {ep_num}" if ep_num is not None else subtitle_path.stem

            lang = (payload.target_language or "Burmese").strip()
            suffix = f"_first{payload.limit}" if payload.limit else ""
            lang_tag = "MY" if lang.casefold() in {"burmese", "myanmar", "my"} else slugify(lang).upper()
            src_ext = subtitle_path.suffix.lower() if subtitle_path.suffix.lower() in {".ass", ".ssa"} else ".srt"
            out_name = (
                f"{display_name} Ep {ep_num}{suffix}_{lang_tag}{src_ext}"
                if ep_num is not None
                else f"{subtitle_path.stem}{suffix}_{lang_tag}{src_ext}"
            )
            output_path = (cfg.output_dir / display_name / out_name).resolve()

            provider = load_provider_config(
                config_path=cfg.config_path,
                model=payload.model or None,
                pass0_model=payload.pass0_model or None,
            )

            vault = ShowVault(cfg.shows_dir / series_slug, series_name=series_slug)
            profile_dirty = False
            if vault.profile.display_name == vault.profile.series_name and display_name != series_slug:
                vault.profile.display_name = display_name
                profile_dirty = True
            if payload.source_language.strip():
                vault.profile.source_language = payload.source_language.strip()
                profile_dirty = True
            if lang:
                vault.profile.target_language = lang
                profile_dirty = True
            if payload.name_style in {"transliterate", "english", "keep_original", "custom"}:
                vault.profile.name_style = payload.name_style
                profile_dirty = True
            if payload.keep_burmese_punctuation:
                vault.profile.burmese_strip_punctuation = False
                profile_dirty = True
            if payload.custom_instructions is not None:
                for rule in payload.custom_instructions:
                    cleaned = rule.strip()
                    if cleaned and cleaned not in vault.profile.custom_instructions:
                        vault.profile.custom_instructions.append(cleaned)
                        profile_dirty = True
            if profile_dirty:
                vault.save_profile()

            formats = [f for f in payload.formats if f in {"srt", "vtt", "ass"}] or ["srt", "vtt"]
            if subtitle_format(subtitle_path) == "ass" and "ass" not in formats:
                formats = ["ass"]
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        job = JobRecord(
            job_id=job_id,
            series_slug=series_slug,
            display_name=vault.profile.display_name,
            episode_label=ep_label,
            subtitle_name=subtitle_path.name,
            subtitle_path=subtitle_path,
            output_path=output_path,
            target_language=lang,
            source_language=payload.source_language.strip() or vault.profile.source_language,
            formats=formats,
            strip_burmese_punctuation=vault.profile.burmese_strip_punctuation,
            pass0_only=payload.pass0_only,
            total_cues=len(active_cues),
            cues=active_cues,
        )
        with jobs_lock:
            jobs[job_id] = job

        def _worker() -> None:
            pool: KeyPoolManager | None = None
            media_hook: OptionalMediaHook | None = None
            job.update(status="running", started_at=time.time(), phase="Preflighting provider")
            try:
                if client_factory is not None:
                    client = client_factory(provider, cfg)
                    pool = client.pool
                else:
                    keys = provider.api_keys
                    if not payload.no_preflight:
                        keys = fast_preflight_keys(provider.base_url, keys, provider.model)
                    pool = KeyPoolManager(keys, strategy="sticky")
                    client = LLMClient(
                        provider.base_url,
                        pool,
                        usage_log_path=cfg.usage_log_path,
                    )
                with job._lock:
                    job._pool = pool

                effective_video_mode = payload.video_mode if payload.video_mode in {"storyboard", "keyframes", "off"} else "storyboard"
                send_frames_active = bool(video_path is not None and effective_video_mode != "off")
                if video_path is not None and send_frames_active:
                    media_hook = OptionalMediaHook(
                        video_path,
                        cfg.cache_path.parent / "media",
                        video_mode=effective_video_mode,
                        tiles_per_storyboard=max(1, min(12, payload.storyboard_tiles)),
                        source_language=job.source_language,
                    )

                options = PipelineOptions(
                    subtitle_path=subtitle_path,
                    output_path=output_path,
                    target_language=lang,
                    source_language=job.source_language,
                    secondary_subtitle_path=secondary_path,
                    video_path=video_path,
                    formats=formats,
                    limit=payload.limit if (payload.limit and payload.limit > 0) else None,
                    batch_size=max(5, min(60, payload.batch_size)),
                    concurrency=max(1, min(8, payload.concurrency)),
                    model=provider.model,
                    pass0_model=provider.pass0_model,
                    run_pass0=payload.run_pass0,
                    pass0_only=payload.pass0_only,
                    run_repair=payload.run_repair,
                    force=payload.force,
                    track_speakers=payload.track_speakers,
                    send_frames=send_frames_active,
                    episode_label=ep_label,
                    cache_path=cfg.cache_path,
                    failure_dir=cfg.cache_path.parent / "failures",
                    input_price_per_m=provider.input_price_per_m,
                    cached_input_price_per_m=provider.cached_input_price_per_m,
                    output_price_per_m=provider.output_price_per_m,
                )

                def _on_progress(done: int, total: int, msg: str) -> None:
                    job.update(done_cues=done, total_cues=max(1, total), phase=msg)

                def _on_cue_update(snapshot_results: dict[int, TranslationResult]) -> None:
                    job.update(results=snapshot_results)

                with RunLock(cfg.cache_path.with_suffix(".lock")):
                    with RunLock(cfg.shows_dir / ".vault.lock"):
                        report = run_episode_pipeline(
                            options=options,
                            vault=vault,
                            client=client,
                            media_hook=media_hook,
                            on_progress=_on_progress,
                            on_cue_update=_on_cue_update,
                        )

                if media_hook is not None:
                    media_hook.cleanup()

                job.update(
                    status="completed",
                    phase="Completed" if not payload.pass0_only else "Glossary locked",
                    done_cues=job.total_cues,
                    finished_at=time.time(),
                    report=report,
                    outputs=list(report.get("outputs") or []),
                    glossary_readable_path=report.get("glossary_readable_path"),
                )
            except BaseException as exc:
                cancelled = "cancelled" in str(exc).casefold()
                job.update(
                    status="cancelled" if cancelled else "failed",
                    phase="Cancelled" if cancelled else "Failed",
                    finished_at=time.time(),
                    error=str(exc),
                )
            finally:
                if pool is not None:
                    pool.close()

        thread = threading.Thread(target=_worker, name=f"subtranslate-job-{job_id}", daemon=True)
        thread.start()
        return {"job": job.snapshot()}

    @app.get("/api/jobs/{job_id}")
    def api_get_job(job_id: str) -> dict[str, Any]:
        return {"job": _get_job(job_id).snapshot()}

    @app.post("/api/jobs/{job_id}/cancel")
    def api_cancel_job(job_id: str) -> dict[str, Any]:
        job = _get_job(job_id)
        job.cancel()
        return {"job": job.snapshot()}

    @app.get("/api/jobs/{job_id}/events")
    async def api_job_events(job_id: str, request: Request) -> StreamingResponse:
        job = _get_job(job_id)

        async def _stream():
            last_version = -1
            while True:
                if await request.is_disconnected():
                    break
                snap = job.snapshot()
                if snap["version"] != last_version:
                    last_version = snap["version"]
                    yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
                if snap["status"] in {"completed", "failed", "cancelled"}:
                    break
                await asyncio.sleep(0.25)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/jobs/{job_id}/cues")
    def api_get_job_cues(job_id: str) -> dict[str, Any]:
        job = _get_job(job_id)
        with job._lock:
            rows = []
            for cue in job.cues:
                res = job.results.get(cue.index)
                rows.append(
                    {
                        "index": cue.index,
                        "timing": cue.timing,
                        "start_ms": cue.start_ms,
                        "end_ms": cue.end_ms,
                        "source": cue.text,
                        "translation": res.translation if res else "",
                        "speaker": res.speaker if res else "",
                        "listener": res.listener if res else "",
                        "quality_flags": list(res.quality_flags) if res else [],
                    }
                )
        return {"job_id": job.job_id, "cues": rows}

    @app.put("/api/jobs/{job_id}/cues/{index}")
    def api_edit_job_cue(job_id: str, index: int, payload: CueEditPayload) -> dict[str, Any]:
        job = _get_job(job_id)
        cleaned = clean_translation(payload.translation, job.target_language, job.strip_burmese_punctuation)
        with job._lock:
            if not any(c.index == index for c in job.cues):
                raise HTTPException(status_code=404, detail=f"Cue index not found: {index}")
            prev = job.results.get(index)
            flags = list(prev.quality_flags) if prev else []
            if "manual_edit" not in flags:
                flags.append("manual_edit")
            job.results[index] = TranslationResult(
                index=index,
                translation=cleaned,
                speaker=payload.speaker if payload.speaker is not None else (prev.speaker if prev else ""),
                listener=payload.listener if payload.listener is not None else (prev.listener if prev else ""),
                quality_flags=flags,
            )
            cues_copy = list(job.cues)
            results_copy = dict(job.results)
            can_export = job.status == "completed" and len(results_copy) == len(cues_copy)
            job.version += 1

        if can_export:
            written = export_subtitles(
                cues_copy,
                results_copy,
                job.output_path,
                job.target_language,
                formats=job.formats,
                partial=False,
                source_path=job.subtitle_path,
                strip_burmese_punctuation=job.strip_burmese_punctuation,
            )
            job.update(outputs=[str(p) for p in written])

        return {"index": index, "translation": cleaned, "exported": can_export}

    @app.get("/api/jobs/{job_id}/download/{fmt}")
    def api_download_job_output(job_id: str, fmt: str) -> FileResponse:
        job = _get_job(job_id)
        norm_fmt = fmt.lower().lstrip(".")
        if norm_fmt == "glossary":
            if not job.glossary_readable_path or not Path(job.glossary_readable_path).is_file():
                raise HTTPException(status_code=404, detail="Glossary file not available for this job")
            p = Path(job.glossary_readable_path)
            return FileResponse(p, filename=p.name, media_type="text/plain; charset=utf-8")
        for out in job.outputs:
            p = Path(out)
            if p.suffix.lower().lstrip(".") == norm_fmt and p.is_file():
                return FileResponse(p, filename=p.name, media_type="text/plain; charset=utf-8")
        raise HTTPException(status_code=404, detail=f"Format '{norm_fmt}' not generated for this job")

    # ------------------------------------------------------------------
    # Usage Telemetry & Legacy Migration
    # ------------------------------------------------------------------
    @app.get("/api/usage")
    def api_get_usage() -> dict[str, Any]:
        return _compute_usage_report(cfg)

    @app.post("/api/migrate")
    def api_migrate_legacy(payload: MigratePayload) -> dict[str, Any]:
        try:
            summary = migrate_legacy_show(
                Path(payload.legacy_show_dir).expanduser(),
                cfg.shows_dir,
                Path(payload.legacy_output_dir).expanduser() if (payload.legacy_output_dir and payload.legacy_output_dir.strip()) else None,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return summary

    return app


def run_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    config_path: Path = Path("api_config.env"),
    shows_dir: Path = Path("shows"),
    output_dir: Path = Path("output"),
    cache_path: Path = Path(".cache/translation_cache.json"),
    open_browser: bool = True,
) -> None:
    """Start Uvicorn serving the local subtranslate workbench."""
    import uvicorn

    settings = WebSettings(
        config_path=config_path,
        shows_dir=shows_dir,
        output_dir=output_dir,
        cache_path=cache_path,
    )
    app = create_app(settings)
    url = f"http://{host}:{port}"
    print(f"subtranslate workbench running at {url}")
    if open_browser and host in {"127.0.0.1", "localhost"}:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
