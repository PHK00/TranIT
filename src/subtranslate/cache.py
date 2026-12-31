"""Resumable per-cue translation cache and cross-process run locking."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .models import Cue, TranslationResult
from .subtitles import atomic_json, digest


class RunLock:
    """Advisory non-blocking file lock preventing concurrent writes to the same cache/vault."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._handle = None

    def __enter__(self) -> RunLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("a+b")
        self._handle.seek(0, 2)
        if self._handle.tell() == 0:
            self._handle.write(b"0")
            self._handle.flush()
        self._handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._handle.close()
            self._handle = None
            raise RuntimeError(f"Another subtranslate process is using {self.path.parent}") from exc
        return self

    def __exit__(self, *args: Any) -> None:
        if self._handle is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    self._handle.seek(0)
                    msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self._handle.close()
            self._handle = None


class TranslationCache:
    """Resumable per-cue translation cache keyed by an explicit run signature."""

    VERSION = 2

    def __init__(self, path: Path | str, signature: dict[str, Any]):
        self.path = Path(path)
        self.key = digest(signature)
        self.data: dict[str, Any] = {"version": self.VERSION, "runs": {}, "pass0_runs": {}}
        if self.path.exists():
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if loaded.get("version") == self.VERSION and isinstance(loaded.get("runs"), dict):
                self.data = loaded
                self.data.setdefault("pass0_runs", {})
            else:
                # Keep legacy caches untouched by writing to a versioned structure only when matching
                raise ValueError(
                    f"Unsupported cache format in {self.path} (expected version {self.VERSION}); "
                    "pass a new --cache path or move the old file aside"
                )
        self.run: dict[str, Any] = self.data["runs"].setdefault(
            self.key, {"signature": signature, "items": {}, "pass0": None}
        )

    def save(self) -> None:
        atomic_json(self.path, self.data)

    def get_pass0(self, pass0_signature: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if pass0_signature is not None:
            stored = self.data.get("pass0_runs", {}).get(digest(pass0_signature))
            if isinstance(stored, dict) and isinstance(stored.get("blueprint"), dict):
                return stored["blueprint"]
        value = self.run.get("pass0")
        return value if isinstance(value, dict) else None

    def set_pass0(self, blueprint: dict[str, Any], pass0_signature: dict[str, Any] | None = None) -> None:
        self.run["pass0"] = blueprint
        if pass0_signature is not None:
            self.data.setdefault("pass0_runs", {})[digest(pass0_signature)] = {
                "signature": pass0_signature,
                "blueprint": blueprint,
            }
        self.save()

    def get(self, cue: Cue) -> TranslationResult | None:
        item = self.run["items"].get(str(cue.index))
        if item and item.get("source_digest") == digest(cue.payload()):
            return TranslationResult.from_dict(item["result"])
        return None

    def put_batch(self, cues: list[Cue], results: list[TranslationResult]) -> None:
        for cue, result in zip(cues, results, strict=True):
            self.run["items"][str(cue.index)] = {
                "source_digest": digest(cue.payload()),
                "result": result.to_dict(),
            }
        self.save()

    def put_single(self, cue: Cue, result: TranslationResult) -> None:
        self.run["items"][str(cue.index)] = {
            "source_digest": digest(cue.payload()),
            "result": result.to_dict(),
        }
        self.save()

    def mark_complete(self, outputs: list[Path], usage: dict[str, Any]) -> None:
        self.run["completion"] = {
            "completed": True,
            "outputs": [str(p) for p in outputs],
            "usage": usage,
        }
        self.save()
