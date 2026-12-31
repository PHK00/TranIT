"""Optional opt-in multimodal hooks: low-cost storyboard contact sheets, keyframes, and Whisper ASR.

Not executed during subtitle-only runs. When ``--video`` is provided, defaults to
``video_mode="storyboard"`` which stitches up to 6 cue-labeled keyframes per batch into
a SINGLE compact JPEG contact sheet (~22x fewer vision tokens than per-cue uploads while
giving the model full visual context for speakers, actions, and scene changes).
"""

from __future__ import annotations

import json
import logging
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import Cue
from .subtitles import atomic_json, digest, file_identity

LOG = logging.getLogger("subtranslate")


def find_binary(name: str, override: str | None = None, search_dirs: list[Path] | None = None) -> str:
    if override:
        p = Path(override).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Missing executable: {p}")
        return str(p)
    for directory in search_dirs or []:
        for suffix in (".exe", ""):
            candidate = Path(directory) / f"{name}{suffix}"
            if candidate.is_file():
                return str(candidate)
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} is required for video frame/ASR processing; install FFmpeg or pass --{name}")
    return found


def _run_subprocess(command: list[str], timeout: int = 120) -> bytes:
    proc = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Media command failed ({command[0]}): {err}")
    return proc.stdout


def compose_storyboard_grid(
    tile_items: list[tuple[int, Path]],
    dest_path: Path,
    *,
    tile_width: int = 480,
    tile_height: int = 270,
    quality: int = 80,
) -> Path:
    """Stitch up to 6 cue-labeled frames into one compact JPEG contact sheet.

    Each tile gets a crisp high-contrast corner label (e.g. ``#12``) so the model can
    correlate visual speakers, expressions, and actions directly to cue indices while
    paying for ONLY ONE image per batch.
    """
    from PIL import Image, ImageDraw, ImageFont

    if not tile_items:
        raise ValueError("tile_items cannot be empty")
    n = len(tile_items)
    cols = 1 if n == 1 else (2 if n <= 4 else 3)
    rows = math.ceil(n / cols)

    canvas = Image.new("RGB", (cols * tile_width, rows * tile_height), color=(18, 18, 18))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("arial.ttf", 18)
    except OSError:
        font = ImageFont.load_default()

    for idx, (cue_num, frame_path) in enumerate(tile_items):
        r = idx // cols
        c = idx % cols
        x0 = c * tile_width
        y0 = r * tile_height
        with Image.open(frame_path) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((tile_width, tile_height))
            ox = x0 + (tile_width - rgb.width) // 2
            oy = y0 + (tile_height - rgb.height) // 2
            canvas.paste(rgb, (ox, oy))

        label = f"#{cue_num}"
        bbox = draw.textbbox((0, 0), label, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pad = 5
        draw.rectangle(
            [x0 + 4, y0 + 4, x0 + 4 + tw + pad * 2, y0 + 4 + th + pad * 2],
            fill=(0, 0, 0),
        )
        draw.text((x0 + 4 + pad, y0 + 4 + pad - bbox[1]), label, fill=(255, 235, 80), font=font)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_path.with_suffix(".tmp.jpg")
    canvas.save(tmp, format="JPEG", quality=quality, optimize=True)
    tmp.replace(dest_path)
    return dest_path


class OptionalMediaHook:
    """Low-cost video enrichment: 1 storyboard grid per batch (default) or keyframes + optional ASR."""

    def __init__(
        self,
        video_path: Path | str,
        cache_dir: Path | str,
        *,
        video_mode: str = "storyboard",  # "storyboard" | "keyframes" | "off"
        tiles_per_storyboard: int = 6,
        max_frames_per_batch: int = 2,
        frame_width: int = 512,
        use_asr: bool = False,
        asr_model: str = "small",
        source_language: str = "",
        device: str = "auto",
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
    ):
        self.video_path = Path(video_path).resolve()
        if not self.video_path.is_file():
            raise FileNotFoundError(f"Video file not found: {self.video_path}")
        if video_mode not in {"storyboard", "keyframes", "off"}:
            raise ValueError(f"Unsupported video_mode: {video_mode!r}")
        self.video_mode = video_mode
        self.tiles_per_storyboard = max(1, min(9, tiles_per_storyboard))
        self.max_frames_per_batch = max(1, min(6, max_frames_per_batch))
        self.frame_width = max(256, min(1024, frame_width))
        self.use_asr = use_asr
        self.asr_model_name = asr_model
        self.source_language = source_language.strip() or None
        self.device = device
        self._asr = None

        if self.use_asr and not self.source_language:
            LOG.warning(
                "ASR enabled without explicit --source-lang; Whisper auto-detection can hallucinate the wrong language "
                "on noisy drama audio. Pass --source-lang (e.g. ko, ja, zh, th) for reliable transcripts."
            )

        self.ffmpeg = find_binary("ffmpeg", ffmpeg, [Path.cwd()])
        self.ffprobe = find_binary("ffprobe", ffprobe, [Path.cwd()])

        vid_key = digest(
            {
                "video": file_identity(self.video_path),
                "mode": self.video_mode,
                "w": self.frame_width,
                "asr": self.asr_model_name if use_asr else None,
            }
        )
        self.workspace = Path(cache_dir) / vid_key
        self.workspace.mkdir(parents=True, exist_ok=True)

    def _extract_frame(self, time_ms: int, width: int | None = None) -> Path:
        w = width or self.frame_width
        dest = self.workspace / f"frame_{time_ms}_{w}.jpg"
        if not dest.exists():
            tmp = dest.with_suffix(".tmp.jpg")
            _run_subprocess(
                [
                    self.ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-ss",
                    f"{time_ms / 1000.0:.3f}",
                    "-i",
                    str(self.video_path),
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale={w}:-2",
                    "-q:v",
                    "5",
                    "-threads",
                    "1",
                    str(tmp),
                ]
            )
            tmp.replace(dest)
        return dest

    def _extract_audio(self, start_ms: int, end_ms: int) -> Path:
        dest = self.workspace / f"audio_{start_ms}_{end_ms}.wav"
        if not dest.exists():
            tmp = dest.with_suffix(".tmp.wav")
            _run_subprocess(
                [
                    self.ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-ss",
                    f"{start_ms / 1000.0:.3f}",
                    "-i",
                    str(self.video_path),
                    "-t",
                    f"{max(0.1, (end_ms - start_ms) / 1000.0):.3f}",
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    str(tmp),
                ]
            )
            tmp.replace(dest)
        return dest

    def _transcribe(self, audio_path: Path) -> list[dict[str, Any]]:
        cache_file = audio_path.with_suffix(".asr.json")
        if cache_file.exists():
            return json.loads(cache_file.read_text(encoding="utf-8"))
        try:
            import ctranslate2
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("Install optional ASR dependencies (`pip install .[asr]`) to use --asr") from exc

        if self._asr is None:
            actual_device = self.device
            if actual_device == "auto":
                try:
                    actual_device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
                except RuntimeError:
                    actual_device = "cpu"
            compute = "float16" if actual_device == "cuda" else "int8"
            LOG.info("Loading Whisper ASR (%s on %s/%s)", self.asr_model_name, actual_device, compute)
            self._asr = WhisperModel(self.asr_model_name, device=actual_device, compute_type=compute)

        segments, _info = self._asr.transcribe(
            str(audio_path),
            language=self.source_language,
            vad_filter=True,
            beam_size=5,
        )
        data = [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segments if s.text.strip()]
        atomic_json(cache_file, data)
        return data

    def _pick_representative_cues(self, batch: list[Cue], count: int) -> list[Cue]:
        """Select ``count`` evenly distributed cues spanning start-to-end of the batch."""
        if len(batch) <= count:
            return list(batch)
        if count == 1:
            return [batch[len(batch) // 2]]
        indices = sorted({round(i * (len(batch) - 1) / (count - 1)) for i in range(count)})
        return [batch[i] for i in indices]

    def prepare_batch(self, batch: list[Cue]) -> dict[str, Any]:
        """Extract one storyboard grid (or bounded keyframes) and/or ASR transcripts for one batch."""
        frames: list[dict[str, Any]] | None = None
        asr_map: dict[int, str] | None = None

        if self.video_mode == "storyboard" and batch:
            sampled = self._pick_representative_cues(batch, self.tiles_per_storyboard)
            tile_items: list[tuple[int, Path]] = []
            for cue in sampled:
                mid_ms = (cue.start_ms + cue.end_ms) // 2
                tile_items.append((cue.index, self._extract_frame(mid_ms, width=480)))

            grid_path = self.workspace / f"storyboard_{batch[0].index}_{batch[-1].index}_{len(tile_items)}.jpg"
            try:
                if not grid_path.exists():
                    compose_storyboard_grid(tile_items, grid_path)
                frames = [
                    {
                        "path": grid_path,
                        "cues": [c.index for c in batch],
                        "storyboard_tiles": [cue_num for cue_num, _p in tile_items],
                    }
                ]
            except ImportError:
                LOG.warning("Pillow not installed; falling back to individual keyframes instead of storyboard grids")
                frames = [
                    {"path": p, "cues": [cue_num]}
                    for cue_num, p in tile_items[: self.max_frames_per_batch]
                ]

        elif self.video_mode == "keyframes" and batch:
            frames = []
            k = min(self.max_frames_per_batch, len(batch))
            chunk_size = max(1, (len(batch) + k - 1) // k)
            for i in range(0, len(batch), chunk_size):
                sub = batch[i : i + chunk_size]
                mid_cue = sub[len(sub) // 2]
                mid_ms = (mid_cue.start_ms + mid_cue.end_ms) // 2
                frame_path = self._extract_frame(mid_ms)
                frames.append({"path": frame_path, "cues": [c.index for c in sub]})

        if self.use_asr and batch:
            start_ms = batch[0].start_ms
            end_ms = max(c.end_ms for c in batch)
            audio_path = self._extract_audio(start_ms, end_ms)
            segments = self._transcribe(audio_path)
            asr_map = {}
            for cue in batch:
                rel_s = (cue.start_ms - start_ms) / 1000.0
                rel_e = (cue.end_ms - start_ms) / 1000.0
                joined = " ".join(seg["text"] for seg in segments if seg["start"] < rel_e and seg["end"] > rel_s).strip()
                if joined:
                    asr_map[cue.index] = joined

        return {"frames": frames, "asr_map": asr_map}

    def cleanup(self) -> None:
        if self.workspace.exists():
            shutil.rmtree(self.workspace, ignore_errors=True)
