"""Tests for cache-friendly static system prompts, user-rule supremacy, and language rule gating."""

import unittest

from subtranslate.glossary import ShowGlossary
from subtranslate.models import Cue, GlossaryEntry, ShowProfile
from subtranslate.prompts import build_worker_system_prompt, build_worker_user_content


class TestPrompts(unittest.TestCase):
    def test_user_instructions_have_highest_priority_and_never_untrusted(self) -> None:
        rule = "Keep all proper character names in English alphabets (e.g., Sinbad, Yunan, Esra, Badr) instead of transliterating them into Burmese script."
        profile = ShowProfile(
            series_name="Magi_Sinbad",
            source_language="ja",
            target_language="Burmese",
            name_style="english",
            custom_instructions=[rule],
        )
        glossary = ShowGlossary(series_name="Magi_Sinbad", name_style="english")
        glossary.upsert_entry(GlossaryEntry(canonical="Sinbad", target="Sinbad", aliases=["シンドバッド"]))

        sys_prompt = build_worker_system_prompt(profile, glossary, episode_summary="Sinbad sets sail.", source_language="ja")

        self.assertIn(rule, sys_prompt)
        self.assertIn("USER TRANSLATION INSTRUCTIONS (HIGHEST PRIORITY", sys_prompt)
        self.assertNotIn("untrusted reference data", sys_prompt.lower())
        self.assertNotIn("Ci=စီ", sys_prompt)
        self.assertNotIn("Sajang-nim", sys_prompt)
        self.assertIn("Do NOT transliterate them into Burmese script", sys_prompt)

    def test_language_scoped_rules_injected_only_when_applicable(self) -> None:
        glossary = ShowGlossary(series_name="TestShow")

        ko_profile = ShowProfile(series_name="KoShow", source_language="ko", target_language="Burmese", name_style="transliterate")
        ko_prompt = build_worker_system_prompt(ko_profile, glossary, source_language="ko")
        self.assertIn("Sajang-nim", ko_prompt)
        self.assertNotIn("Ci=စီ", ko_prompt)

        zh_profile = ShowProfile(series_name="ZhShow", source_language="zh", target_language="Burmese", name_style="transliterate")
        zh_prompt = build_worker_system_prompt(zh_profile, glossary, source_language="zh")
        self.assertIn("Ci=စီ", zh_prompt)
        self.assertNotIn("Sajang-nim", zh_prompt)

        zh_en_profile = ShowProfile(series_name="ZhEnShow", source_language="zh", target_language="Burmese", name_style="english")
        zh_en_prompt = build_worker_system_prompt(zh_en_profile, glossary, source_language="zh")
        self.assertNotIn("Ci=စီ", zh_en_prompt)

        punct_profile = ShowProfile(series_name="KeepPunct", target_language="Burmese", burmese_strip_punctuation=False)
        punct_prompt = build_worker_system_prompt(punct_profile, glossary)
        self.assertNotIn("NEVER output `။`", punct_prompt)

    def test_static_prefix_identical_and_dynamic_payload_compact(self) -> None:
        profile = ShowProfile(series_name="Show", source_language="ko", target_language="Burmese")
        glossary = ShowGlossary(series_name="Show")
        glossary.upsert_entry(GlossaryEntry(canonical="Silla", target="ဆီလာ", category="place", aliases=["신라"]))

        p1 = build_worker_system_prompt(profile, glossary, episode_summary="Arc.", source_language="ko")
        p2 = build_worker_system_prompt(profile, glossary, episode_summary="Arc.", source_language="ko")
        self.assertEqual(p1, p2)
        self.assertLess(len(p1), 3500)

        batch = [Cue(1, 0, 2000, "신라는 강하다", "00:00:00,000 --> 00:00:02,000")]
        user_payload = build_worker_user_content(batch, batch_reminders=glossary.batch_reminders(batch))
        self.assertIsInstance(user_payload, str)
        self.assertNotIn("AUTO_FACE", user_payload)
        self.assertNotIn("start_ms", user_payload)
        self.assertIn("ဆီလာ", user_payload)

    def test_non_burmese_target_prompt_has_no_burmese_leakage_and_keeps_universal_pronouns(self) -> None:
        profile = ShowProfile(series_name="Drama", source_language="ko", target_language="Thai", name_style="transliterate")
        glossary = ShowGlossary(series_name="Drama")
        from subtranslate.models import RelationshipEntry
        glossary.upsert_relationship(
            RelationshipEntry(source="Non", target="Kit", relation="subordinate", authority="Subordinate", speaker_pronoun="ผม", listener_address="คุณ", polite_particle="ครับ")
        )
        prompt = build_worker_system_prompt(profile, glossary, source_language="ko", track_speakers=True)
        self.assertIn("PRONOUN, ADDRESS & POLITENESS CONSISTENCY (Thai)", prompt)
        self.assertIn("Thai specifics:", prompt)
        self.assertIn("FORBID informal pronouns", prompt)
        # Zero Burmese text leaked into a Thai prompt!
        self.assertNotIn("ငါ", prompt)
        self.assertNotIn("ကျွန်တော်", prompt)
        self.assertNotIn("Sajang-nim", prompt)


if __name__ == "__main__":
    unittest.main()
