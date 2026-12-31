"""Quantitative tests verifying every cost, token, caching, and latency optimization."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest.mock import patch

from PIL import Image

from subtranslate.batching import build_dialogue_batches
from subtranslate.cli import main
from subtranslate.client import KeyPoolManager, LLMClient
from subtranslate.glossary import ShowGlossary
from subtranslate.media import compose_storyboard_grid
from subtranslate.models import Cue, GlossaryEntry, RelationshipEntry, ShowProfile
from subtranslate.pipeline import PipelineOptions, run_episode_pipeline
from subtranslate.prompts import build_worker_system_prompt, build_worker_user_content
from subtranslate.show_vault import ShowVault


class _FakeResp:
    def __init__(self, payload: dict[str, Any]):
        self.status_code = 200
        self.ok = True
        self.headers: dict[str, str] = {}
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload

    def close(self) -> None:
        pass

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args: Any) -> None:
        pass


class TestOptimizations(unittest.TestCase):
    def test_episode_scoped_glossary_cuts_prompt_size_by_over_75_percent_on_large_series(self) -> None:
        # Simulate a 25-episode show with 100 saved characters & verbose notes
        full = ShowGlossary(series_name="BigSeries")
        for i in range(1, 101):
            full.upsert_entry(
                GlossaryEntry(
                    canonical=f"Hero{i:03d}",
                    target=f"ဟီးရိုး{i:03d}",
                    category="character",
                    gender="male",
                    self_pronoun="ကျွန်တော်",
                    polite_particle="ဗျာ",
                    aliases=[f"별명{i:03d}", f"AliasA{i:03d}", f"AliasB{i:03d}", f"AliasC{i:03d}", f"AliasD{i:03d}"],
                    notes=f"Detailed recurring character number {i} who fought in the great eastern campaign across multiple arcs.",
                )
            )
        for i in range(1, 50):
            full.upsert_relationship(
                RelationshipEntry(
                    source=f"Hero{i:03d}",
                    target=f"Hero{i + 1:03d}",
                    relation="ally",
                    authority="Equal",
                    speaker_pronoun="ငါ",
                    listener_address="မင်း",
                    speech_note="Long descriptive speech note about their camaraderie during the long war.",
                )
            )

        # Episode 23 only mentions 8 of the 100 characters
        ep23_cues = [
            Cue(idx, idx * 2000, idx * 2000 + 1800, f"Hero{idx:03d} spoke to Hero{idx + 1:03d}.", "t")
            for idx in range(1, 9)
        ]
        subset = full.episode_subset(ep23_cues)
        self.assertLessEqual(len(subset.entries), 10)
        self.assertEqual(len(full.entries), 100)  # Full vault untouched!

        verbose_full = full.render_for_prompt(compact=False)
        compact_ep = subset.render_for_prompt(compact=True)
        # Episode-scoped + compact rendering must slash prompt chars by > 80%!
        self.assertLess(len(compact_ep), len(verbose_full) * 0.20)

    def test_batch1_cache_warmup_completes_before_parallel_fanout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            srt = tmp / "Warmup Ep 1.srt"
            cues_text = []
            for i in range(1, 13):
                start_s = (i - 1) * 2
                cues_text.append(f"{i}\n00:00:{start_s:02d},000 --> 00:00:{start_s + 1:02d},500\nLine {i}.\n")
            srt.write_text("\n".join(cues_text), encoding="utf-8")

            vault = ShowVault(tmp / "shows" / "Warmup", series_name="Warmup")
            pool = KeyPoolManager(["sk-k1", "sk-k2", "sk-k3"], strategy="sticky")

            events: list[str] = []
            lock = threading.Lock()

            def fake_post(url: str, json: dict[str, Any], timeout: Any, allow_redirects: bool = False) -> _FakeResp:
                payload = json["messages"][1]["content"]
                parsed = __import__("json").loads(payload)
                first_i = parsed["cues"][0]["i"]
                with lock:
                    events.append(f"start:{first_i}")
                if first_i == 1:
                    time.sleep(0.05)
                with lock:
                    events.append(f"end:{first_i}")
                items = [{"i": c["i"], "t": f"မင်္ဂလာပါ {c['i']}"} for c in parsed["cues"]]
                return _FakeResp(
                    {
                        "choices": [{"finish_reason": "stop", "message": {"content": __import__("json").dumps({"items": items})}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    }
                )

            for slot in pool._slots:
                slot["session"].post = fake_post

            client = LLMClient("https://api.example.com/v1", pool)
            try:
                opts = PipelineOptions(
                    subtitle_path=srt,
                    output_path=tmp / "out" / "Warmup Ep 1_MY.srt",
                    model="test",
                    batch_size=4,
                    concurrency=3,
                    run_pass0=False,
                    run_repair=False,
                    cache_path=tmp / ".cache" / "cache.json",
                )
                run_episode_pipeline(options=opts, vault=vault, client=client)
            finally:
                pool.close()

            # Batch 1 (starting at cue 1) MUST finish ('end:1') BEFORE batch 2 (cue 5) starts!
            self.assertLess(events.index("end:1"), events.index("start:5"))

    def test_batch_mode_preflights_once_across_multiple_episodes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ep_dir = tmp / "eps"
            ep_dir.mkdir()
            for ep in (1, 2, 3):
                (ep_dir / f"Demo Ep {ep}.srt").write_text(
                    f"1\n00:00:01,000 --> 00:00:03,000\nEpisode {ep} line.\n",
                    encoding="utf-8",
                )

            preflight_calls = 0

            def fake_preflight(base_url: str, keys: list[str], model: str, **kwargs: Any) -> list[str]:
                nonlocal preflight_calls
                preflight_calls += 1
                return keys

            def fake_pipeline(*, options: PipelineOptions, vault: ShowVault, client: LLMClient, **kwargs: Any) -> dict[str, Any]:
                return {
                    "outputs": [str(options.output_path)],
                    "glossary_path": str(vault.glossary_path),
                    "total_cues": 1,
                    "batches_count": 1,
                    "normalized_cues": 0,
                    "repaired_cues": 0,
                    "remaining_glossary_warnings": 0,
                    "usage": {"calls": 1, "prompt_tokens": 100, "cached_tokens": 50, "completion_tokens": 20, "total_tokens": 120, "cache_hit_rate": 0.5},
                }

            with patch("subtranslate.cli.fast_preflight_keys", side_effect=fake_preflight), patch(
                "subtranslate.cli.run_episode_pipeline", side_effect=fake_pipeline
            ), patch.dict("os.environ", {"LLM_BASE_URL": "https://api.example.com/v1", "LLM_API_KEYS": "sk-1,sk-2", "LLM_MODEL": "m"}):
                rc = main(
                    [
                        "batch",
                        str(ep_dir),
                        "--shows-dir",
                        str(tmp / "shows"),
                        "--output-dir",
                        str(tmp / "out"),
                        "--cache",
                        str(tmp / ".cache" / "c.json"),
                        "--log",
                        str(tmp / ".cache" / "l.log"),
                        "--quiet",
                    ]
                )
            self.assertEqual(rc, 0)
            # Preflight ran ONCE for the whole 3-episode series, NOT 3 times!
            self.assertEqual(preflight_calls, 1)

    def test_storyboard_sends_one_image_for_30_cues_and_static_prefix_stays_identical(self) -> None:
        cues = [Cue(i, i * 2000, i * 2000 + 1800, f"Dialogue {i}.", "t") for i in range(1, 31)]
        batches = build_dialogue_batches(cues, batch_size=30)
        self.assertEqual(len(batches), 1)

        profile = ShowProfile(series_name="S", source_language="ko", target_language="Burmese")
        glossary = ShowGlossary(series_name="S")
        sys_a = build_worker_system_prompt(profile, glossary, episode_summary="Arc.", source_language="ko")
        sys_b = build_worker_system_prompt(profile, glossary, episode_summary="Arc.", source_language="ko")
        self.assertEqual(sys_a, sys_b)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tiles = []
            for n in (1, 7, 13, 19, 25, 30):
                p = tmp / f"{n}.jpg"
                Image.new("RGB", (480, 270), color=(40, 80, 120)).save(p, "JPEG")
                tiles.append((n, p))
            grid = compose_storyboard_grid(tiles, tmp / "grid.jpg")
            parts = build_worker_user_content(
                cues,
                frame_images=[{"path": grid, "cues": [c.index for c in cues], "storyboard_tiles": [n for n, _ in tiles]}],
            )
            assert isinstance(parts, list)
            # 30 cues represented by 6 labeled frames packed into EXACTLY 1 image!
            self.assertEqual(sum(1 for p in parts if p.get("type") == "image_url"), 1)


if __name__ == "__main__":
    unittest.main()
