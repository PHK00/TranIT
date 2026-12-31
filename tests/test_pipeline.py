"""End-to-end mocked tests for Pass 0 -> Pass 1 -> Pass 2, cross-episode consistency, resume, and key pool."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from subtranslate.client import KeyPoolManager, LLMClient, parse_json_lenient
from subtranslate.pipeline import PipelineOptions, run_episode_pipeline
from subtranslate.show_vault import ShowVault


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> dict[str, Any]:
        return self._payload

    def close(self) -> None:
        pass

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        pass


def _make_chat_resp(content_obj: dict[str, Any], prompt_tok: int = 400, cached_tok: int = 250, comp_tok: int = 80) -> _FakeResponse:
    return _FakeResponse(
        200,
        {
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content_obj, ensure_ascii=False)}}],
            "usage": {
                "prompt_tokens": prompt_tok,
                "completion_tokens": comp_tok,
                "prompt_tokens_details": {"cached_tokens": cached_tok},
            },
        },
    )


class TestPipeline(unittest.TestCase):
    def test_parse_json_lenient_recovers_fences_preamble_and_trailing_commas(self) -> None:
        messy = 'Sure, here is the JSON:\n```json\n{"items": [{"i": 1, "t": "hello",},]}\n```'
        parsed = parse_json_lenient(messy)
        self.assertEqual(parsed, {"items": [{"i": 1, "t": "hello"}]})

    def test_sticky_key_pool_reuses_primary_key_and_fails_over_on_401(self) -> None:
        pool = KeyPoolManager(["sk-key-0", "sk-key-1", "sk-key-2"], strategy="sticky")
        used_keys: list[str] = []

        def make_post(idx: int):
            def _post(url: str, json: dict[str, Any], timeout: Any, allow_redirects: bool = False) -> _FakeResponse:
                used_keys.append(f"key-{idx}")
                if idx == 0 and len(used_keys) == 3:
                    return _FakeResponse(401)
                return _FakeResponse(200, {"ok": True})

            return _post

        for i, slot in enumerate(pool._slots):
            slot["session"].post = make_post(i)

        try:
            pool.post("https://example.com/v1/chat/completions", {})
            pool.post("https://example.com/v1/chat/completions", {})
            pool.post("https://example.com/v1/chat/completions", {})
            pool.post("https://example.com/v1/chat/completions", {})
            self.assertEqual(used_keys, ["key-0", "key-0", "key-0", "key-1", "key-1"])
            self.assertEqual(pool.healthy_count(), 2)
        finally:
            pool.close()

    def test_e2e_two_episodes_pass0_pass1_pass2_and_cache_resume(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            ep1 = tmp_path / "Sword & Silence Ep 1.srt"
            ep1.write_text(
                "1\n00:00:01,000 --> 00:00:03,000\n고구려와 백제와 신라가 싸웠다\n\n"
                "2\n00:00:04,000 --> 00:00:06,000\n신라는 위기에 처했다\n\n"
                "3\n00:00:07,000 --> 00:00:09,000\n윤계 소문이 나섰다\n",
                encoding="utf-8",
            )
            ep2 = tmp_path / "Sword & Silence Ep 2.srt"
            ep2.write_text(
                "1\n00:00:01,000 --> 00:00:03,000\n연개소문이 신라로 향했다\n",
                encoding="utf-8",
            )

            vault = ShowVault(tmp_path / "shows" / "Sword_Silence", series_name="Sword_Silence")
            pool = KeyPoolManager(["sk-test-key"], strategy="sticky")
            call_log: list[str] = []

            def fake_post(url: str, json: dict[str, Any], timeout: Any, allow_redirects: bool = False) -> _FakeResponse:
                msgs = json["messages"]
                sys_text = msgs[0]["content"]
                user_text = msgs[1]["content"]

                if "preparing a show glossary" in sys_text:
                    call_log.append("pass0")
                    if "연개소문이 신라로 향했다" in user_text:
                        return _make_chat_resp(
                            {
                                "episode_summary": "Ep 2 conflict escalates.",
                                "glossary": [
                                    {"canonical": "Silla", "target": "ရှီလာ", "category": "place", "aliases": ["신라"]},
                                    {"canonical": "Yeon Gaesomun", "target": "ယွန်းဂဲဆိုမွန်း", "category": "character", "aliases": ["연개소문"]},
                                    {"canonical": "Wei Zheng", "target": "ဝေဂျင်း", "category": "character", "aliases": ["위징"]},
                                ],
                                "relationships": [],
                            },
                            prompt_tok=300,
                            cached_tok=0,
                            comp_tok=90,
                        )
                    return _make_chat_resp(
                        {
                            "episode_summary": "The Three Kingdoms clash as Yeon Gaesomun rises.",
                            "glossary": [
                                {"canonical": "Silla", "target": "ဆီလာ", "category": "place", "aliases": ["신라"]},
                                {"canonical": "Yeon Gaesomun", "target": "ယွန်းဂဲဆိုမွန်း", "category": "character", "aliases": ["연개소문", "윤계 소문"]},
                            ],
                            "relationships": [],
                        },
                        prompt_tok=350,
                        cached_tok=0,
                        comp_tok=110,
                    )

                if "targeted consistency repair" in sys_text:
                    call_log.append("repair")
                    return _make_chat_resp(
                        {"items": [{"i": 3, "t": "ယွန်းဂဲဆိုမွန်း ရှေ့ထွက်လာခဲ့တယ်"}]},
                        prompt_tok=220,
                        cached_tok=0,
                        comp_tok=30,
                    )

                call_log.append("worker")
                if "연개소문이 신라로 향했다" in user_text:
                    self.assertIn("Silla (신라) => ဆီလာ", sys_text)
                    self.assertIn("[NO:ရှီလာ]", sys_text)
                    return _make_chat_resp({"items": [{"i": 1, "t": "ယွန်းဂဲဆိုမွန်းက ဆီလာဆီ ဦးတည်သွားခဲ့တယ်"}]})

                return _make_chat_resp(
                    {
                        "items": [
                            {"i": 1, "t": "ဂိုဂူလျော ဘတ်ဂျဲနဲ့ ဆီလာတို့ တိုက်ခိုက်ခဲ့ကြတယ်"},
                            {"i": 2, "t": "ဆီလာဟာ အန္တရာယ်ကျရောက်နေတယ်"},
                            {"i": 3, "t": "ယွန်းခယ်ဆိုမွန်း ရှေ့ထွက်လာခဲ့တယ်"},
                        ]
                    }
                )

            pool._slots[0]["session"].post = fake_post
            client = LLMClient("https://api.example.com/v1", pool, usage_log_path=tmp_path / ".cache" / "usage.jsonl")

            try:
                opts1 = PipelineOptions(
                    subtitle_path=ep1,
                    output_path=tmp_path / "out" / "Sword & Silence Ep 1_MY.srt",
                    target_language="Burmese",
                    source_language="ko",
                    model="test-model",
                    cache_path=tmp_path / ".cache" / "cache.json",
                    failure_dir=tmp_path / ".cache" / "failures",
                    input_price_per_m=0.15,
                    cached_input_price_per_m=0.0375,
                    output_price_per_m=0.60,
                )
                rep1 = run_episode_pipeline(options=opts1, vault=vault, client=client)
                self.assertEqual(call_log, ["pass0", "worker", "repair"])
                self.assertEqual(rep1["repaired_cues"], 1)
                self.assertEqual(rep1["remaining_glossary_warnings"], 0)
                self.assertIn("estimated_cost_usd", rep1["usage"])
                ep1_text = (tmp_path / "out" / "Sword & Silence Ep 1_MY.srt").read_text(encoding="utf-8")
                self.assertIn("ယွန်းဂဲဆိုမွန်း", ep1_text)
                self.assertNotIn("ယွန်းခယ်ဆိုမွန်း", ep1_text)

                calls_before = len(call_log)
                rep1_cached = run_episode_pipeline(options=opts1, vault=vault, client=client)
                self.assertEqual(len(call_log), calls_before)
                self.assertEqual(rep1_cached["total_cues"], 3)

                opts2 = PipelineOptions(
                    subtitle_path=ep2,
                    output_path=tmp_path / "out" / "Sword & Silence Ep 2_MY.srt",
                    target_language="Burmese",
                    source_language="ko",
                    model="test-model",
                    cache_path=tmp_path / ".cache" / "cache.json",
                    failure_dir=tmp_path / ".cache" / "failures",
                )
                rep2 = run_episode_pipeline(options=opts2, vault=vault, client=client)
                self.assertEqual(rep2["remaining_glossary_warnings"], 0)
                ep2_text = (tmp_path / "out" / "Sword & Silence Ep 2_MY.srt").read_text(encoding="utf-8")
                self.assertIn("ယွန်းဂဲဆိုမွန်း", ep2_text)
                self.assertIn("ဆီလာ", ep2_text)

                # Even AFTER Ep 2 added new character Wei Zheng to glossary.json,
                # rerunning Ep 1 MUST still be a 100% 0-call local cache hit!
                calls_after_ep2 = len(call_log)
                rep1_after_ep2 = run_episode_pipeline(options=opts1, vault=vault, client=client)
                self.assertEqual(len(call_log), calls_after_ep2)
                self.assertEqual(rep1_after_ep2["total_cues"], 3)
            finally:
                pool.close()


if __name__ == "__main__":
    unittest.main()
