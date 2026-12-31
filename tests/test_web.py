"""Tests for the local FastAPI web workbench and desktop runtime configuration."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import requests
import uvicorn

from subtranslate.desktop import resolve_runtime_settings
from subtranslate.models import UsageSummary
from subtranslate.web import WebSettings, create_app


class _FakePool:
    size = 1

    def cancel(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeWebClient:
    """Deterministic fake LLM client for end-to-end web job tests."""

    def __init__(self, usage_log_path: Path):
        self.pool = _FakePool()
        self.usage = UsageSummary()
        self.usage_log_path = usage_log_path

    def request_json(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        request_type: str,
        validator: Any,
        **_kwargs: Any,
    ) -> Any:
        self.usage.calls += 1
        self.usage.prompt_tokens += 400
        self.usage.cached_tokens += 280 if request_type == "worker" else 0
        self.usage.completion_tokens += 80
        if request_type == "pass0":
            self.usage.pass0_calls += 1
            raw = {
                "episode_summary": "Lin Mo warns Su Qing at the Jade Gate.",
                "glossary": [
                    {
                        "canonical": "Lin Mo",
                        "target": "လင်းမို",
                        "category": "character",
                        "gender": "male",
                        "self_pronoun": "ကျွန်တော်",
                    },
                    {
                        "canonical": "Su Qing",
                        "target": "စုချင်း",
                        "category": "character",
                        "gender": "female",
                        "self_pronoun": "ကျွန်မ",
                    },
                ],
                "relationships": [
                    {
                        "source": "Lin Mo",
                        "target": "Su Qing",
                        "relation": "partner",
                        "authority": "Equal",
                        "speaker_pronoun": "ကျွန်တော်",
                        "listener_address": "စုချင်း",
                    }
                ],
            }
        else:
            self.usage.worker_calls += 1
            raw = {
                "items": [
                    {"i": 1, "t": "စုချင်း မြန်မြန်လာပါ", "spk": "Lin Mo", "lst": "Su Qing"},
                    {"i": 2, "t": "ကျွန်မ လင်းမိုနောက်က လိုက်လာပြီ", "spk": "Su Qing", "lst": "Lin Mo"},
                ]
            }

        self.usage_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.usage_log_path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "ts": "2026-12-31T10:00:00Z",
                        "type": request_type,
                        "provider": "mock.local",
                        "model": model,
                        "status": 200,
                        "attempt": 0,
                        "prompt_tokens": 400,
                        "cached_tokens": 280 if request_type == "worker" else 0,
                        "completion_tokens": 80,
                    }
                )
                + "\n"
            )
        return validator(raw)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class WebWorkbenchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.settings = WebSettings(
            config_path=self.root / "api_config.env",
            shows_dir=self.root / "shows",
            output_dir=self.root / "output",
            cache_path=self.root / ".cache" / "translation_cache.json",
            mode="portable",
        )
        self.app = create_app(
            self.settings,
            client_factory=lambda _provider, cfg: _FakeWebClient(cfg.usage_log_path),
        )
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                r = requests.get(f"{self.base}/api/health", timeout=0.5)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.05)

    def tearDown(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=3.0)
        self._tmp.cleanup()

    def test_static_ui_and_health(self) -> None:
        r_idx = requests.get(f"{self.base}/", timeout=2)
        self.assertEqual(r_idx.status_code, 200)
        self.assertIn("subtranslate", r_idx.text)
        self.assertIn("Cue spotting sheet", r_idx.text)

        r_css = requests.get(f"{self.base}/static/styles.css", timeout=2)
        self.assertEqual(r_css.status_code, 200)
        self.assertIn("--accent: #d99b43", r_css.text)

        r_js = requests.get(f"{self.base}/static/app.js", timeout=2)
        self.assertEqual(r_js.status_code, 200)

        h = requests.get(f"{self.base}/api/health", timeout=2).json()
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["mode"], "portable")

    def test_config_masks_keys_and_preserves_existing(self) -> None:
        secret = "sk-super-secret-value-9876"
        res = requests.put(
            f"{self.base}/api/config",
            json={
                "base_url": "https://api.example.com/v1",
                "model": "gemini-helium",
                "pass0_model": "",
                "api_keys": secret,
                "input_price_per_m": 0.25,
                "cached_input_price_per_m": 0.05,
                "output_price_per_m": 1.0,
            },
            timeout=2,
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["configured"])
        self.assertEqual(body["key_count"], 1)
        self.assertNotIn(secret, json.dumps(body))
        self.assertEqual(body["key_previews"], ["sk-••••9876"])

        # Updating model without re-sending api_keys keeps existing key intact
        res2 = requests.put(
            f"{self.base}/api/config",
            json={
                "base_url": "https://api.example.com/v1",
                "model": "gemini-2.5-flash",
                "pass0_model": "gemini-2.5-flash-lite",
                "api_keys": None,
                "input_price_per_m": 0.15,
                "cached_input_price_per_m": 0.0375,
                "output_price_per_m": 0.6,
            },
            timeout=2,
        )
        self.assertEqual(res2.status_code, 200)
        body2 = res2.json()
        self.assertEqual(body2["model"], "gemini-2.5-flash")
        self.assertEqual(body2["key_count"], 1)
        self.assertEqual(body2["key_previews"], ["sk-••••9876"])

    def test_show_glossary_relationship_crud_and_comma_safe_rules(self) -> None:
        r_create = requests.post(
            f"{self.base}/api/shows",
            json={
                "series_name": "Jade Sword",
                "source_language": "zh",
                "target_language": "Burmese",
                "name_style": "transliterate",
            },
            timeout=2,
        )
        self.assertEqual(r_create.status_code, 200)
        slug = r_create.json()["profile"]["series_name"]

        rule_with_commas = "Keep character names in English alphabet (e.g., Sinbad, Yunan, Ja'far)"
        r_prof = requests.put(
            f"{self.base}/api/shows/{slug}/profile",
            json={"name_style": "english", "custom_instructions": [rule_with_commas]},
            timeout=2,
        )
        self.assertEqual(r_prof.status_code, 200)
        self.assertEqual(r_prof.json()["profile"]["custom_instructions"], [rule_with_commas])

        # Upsert glossary entry
        r_entry = requests.put(
            f"{self.base}/api/shows/{slug}/glossary/entry",
            json={
                "canonical": "Lin Mo",
                "target": "လင်းမို",
                "category": "character",
                "gender": "male",
                "self_pronoun": "ကျွန်တော်",
                "aliases": ["林墨"],
                "never_use": ["လင်မိုး"],
            },
            timeout=2,
        )
        self.assertEqual(r_entry.status_code, 200)
        self.assertEqual(len(r_entry.json()["glossary"]["entries"]), 1)

        # Upsert relationship
        r_rel = requests.put(
            f"{self.base}/api/shows/{slug}/glossary/relationship",
            json={
                "source": "Lin Mo",
                "target": "Master Shen",
                "relation": "disciple",
                "authority": "Subordinate",
                "speaker_pronoun": "တပည့်",
                "listener_address": "ဆရာ",
                "forbid_informal": True,
            },
            timeout=2,
        )
        self.assertEqual(r_rel.status_code, 200)
        self.assertEqual(len(r_rel.json()["glossary"]["relationships"]), 1)

        # Export readable sheet
        r_exp = requests.get(f"{self.base}/api/shows/{slug}/glossary/export", timeout=2)
        self.assertEqual(r_exp.status_code, 200)
        self.assertIn("Lin Mo => လင်းမို", r_exp.text)

        # Delete relationship and entry
        r_drel = requests.delete(
            f"{self.base}/api/shows/{slug}/glossary/relationship",
            params={"source": "Lin Mo", "target": "Master Shen"},
            timeout=2,
        )
        self.assertEqual(r_drel.status_code, 200)
        self.assertEqual(len(r_drel.json()["glossary"]["relationships"]), 0)

        r_dent = requests.delete(f"{self.base}/api/shows/{slug}/glossary/entry/Lin Mo", timeout=2)
        self.assertEqual(r_dent.status_code, 200)
        self.assertEqual(len(r_dent.json()["glossary"]["entries"]), 0)

    def test_inspect_job_run_sse_inline_cue_edit_and_usage(self) -> None:
        # Configure provider
        requests.put(
            f"{self.base}/api/config",
            json={
                "base_url": "https://api.example.com/v1",
                "model": "gemini-helium",
                "api_keys": "sk-test-key-123456",
                "input_price_per_m": 0.25,
                "cached_input_price_per_m": 0.05,
                "output_price_per_m": 1.0,
            },
            timeout=2,
        )

        srt = (
            "1\n00:00:01,000 --> 00:00:03,200\nSu Qing, hurry up.\n\n"
            "2\n00:00:03,600 --> 00:00:05,800\nI am right behind you, Lin Mo.\n"
        )
        insp = requests.post(
            f"{self.base}/api/subtitles/inspect",
            json={"filename": "Jade Sword Ep 1.srt", "content": srt},
            timeout=2,
        ).json()
        self.assertEqual(insp["cue_count"], 2)
        self.assertEqual(insp["detected_show"], "Jade Sword")
        self.assertEqual(insp["detected_episode"], "Ep 1")

        # Launch translation job
        job_resp = requests.post(
            f"{self.base}/api/jobs",
            json={
                "subtitle_filename": "Jade Sword Ep 1.srt",
                "subtitle_content": srt,
                "target_language": "Burmese",
                "no_preflight": True,
            },
            timeout=3,
        )
        self.assertEqual(job_resp.status_code, 200)
        job_id = job_resp.json()["job"]["job_id"]

        # Read SSE events until completion
        seen_statuses: list[str] = []
        with requests.get(f"{self.base}/api/jobs/{job_id}/events", stream=True, timeout=10) as stream:
            for line in stream.iter_lines(decode_unicode=True):
                if line and line.startswith("data: "):
                    snap = json.loads(line[6:])
                    seen_statuses.append(snap["status"])
                    if snap["status"] in {"completed", "failed", "cancelled"}:
                        break
        self.assertIn("completed", seen_statuses)

        # Fetch translated cues
        cues_data = requests.get(f"{self.base}/api/jobs/{job_id}/cues", timeout=2).json()
        self.assertEqual(len(cues_data["cues"]), 2)
        self.assertEqual(cues_data["cues"][0]["speaker"], "Lin Mo")
        self.assertEqual(cues_data["cues"][0]["translation"], "စုချင်း မြန်မြန်လာပါ")

        # Inline edit cue #1 and confirm exported SRT updates immediately
        edit_resp = requests.put(
            f"{self.base}/api/jobs/{job_id}/cues/1",
            json={"translation": "စုချင်း မြန်မြန်လာခဲ့ပါ"},
            timeout=2,
        )
        self.assertEqual(edit_resp.status_code, 200)
        self.assertTrue(edit_resp.json()["exported"])

        dl = requests.get(f"{self.base}/api/jobs/{job_id}/download/srt", timeout=2)
        self.assertEqual(dl.status_code, 200)
        self.assertIn("စုချင်း မြန်မြန်လာခဲ့ပါ", dl.text)

        # Usage telemetry reflects measured calls & estimated cost
        usage = requests.get(f"{self.base}/api/usage", timeout=2).json()
        self.assertEqual(usage["totals"]["calls"], 2)
        self.assertEqual(usage["totals"]["cached_tokens"], 280)
        self.assertIsNotNone(usage["totals"]["estimated_cost_usd"])

    def test_resolve_runtime_settings_portable(self) -> None:
        settings = resolve_runtime_settings(portable=True, data_dir=self.root / "portable_box")
        self.assertEqual(settings.mode, "portable")
        self.assertEqual(settings.shows_dir, (self.root / "portable_box" / "shows").resolve())
        self.assertEqual(settings.config_path, (self.root / "portable_box" / "api_config.env").resolve())


if __name__ == "__main__":
    unittest.main()
