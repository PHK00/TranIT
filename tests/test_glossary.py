"""Tests for multilingual glossary matching, cross-episode locking, English names, and drift repair."""

from pathlib import Path
import tempfile
import unittest

from subtranslate.glossary import ShowGlossary, alias_matches_text
from subtranslate.models import Cue, GlossaryEntry, RelationshipEntry, TranslationResult


class TestGlossary(unittest.TestCase):
    def test_multilingual_alias_matching_korean_japanese_chinese_and_latin(self) -> None:
        self.assertTrue(alias_matches_text("김춘추", "김춘추를 당장 불러라"))
        self.assertTrue(alias_matches_text("신라", "신라는 백제와 맞섰다"))
        self.assertTrue(alias_matches_text("윤계소문", "아 윤계 소문 살아있는 한"))
        self.assertTrue(alias_matches_text("葦人", "葦人、パスだ！"))
        self.assertTrue(alias_matches_text("福田", "福田監督の指示だ"))
        self.assertTrue(alias_matches_text("萧炎", "萧炎师兄小心"))
        self.assertTrue(alias_matches_text("Kim Chun-chu", "Tell Kim Chun Chu immediately."))
        self.assertTrue(alias_matches_text("Kit", "Kit left early."))
        self.assertFalse(alias_matches_text("Kit", "He walked into the kitchen."))

    def test_cross_episode_locking_protects_ep1_spellings_and_absorbs_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gpath = Path(td) / "glossary.json"
            glossary = ShowGlossary(gpath, series_name="Sword_Silence", name_style="transliterate")

            ep1_bp = {
                "glossary": [
                    {
                        "canonical": "Kim Chun-chu",
                        "target": "ကင်မ်ချွန်းချူး",
                        "category": "character",
                        "aliases": ["김춘추", "김춘초", "Chun-chu"],
                        "notes": "Silla minister",
                    },
                    {
                        "canonical": "Silla",
                        "target": "ဆီလာ",
                        "category": "place",
                        "aliases": ["신라"],
                    },
                ],
                "relationships": [
                    {
                        "source": "Kim Chun-chu",
                        "target": "Kim Beop-min",
                        "relation": "father",
                        "authority": "Superior",
                    }
                ],
            }
            stats1 = glossary.merge_pass0_blueprint(ep1_bp, episode_label="Ep 1")
            self.assertEqual(stats1["entries_added"], 2)
            glossary.save()

            reloaded = ShowGlossary.load(gpath)
            ep2_bp = {
                "glossary": [
                    {
                        "canonical": "김춘추",
                        "target": "ဂင်ချွန်းချူး",
                        "category": "character",
                        "aliases": ["김춘출", "Kim Chun Chu"],
                    },
                    {
                        "canonical": "Silla",
                        "target": "ရှီလာ",
                        "category": "place",
                        "aliases": ["Shilla"],
                    },
                ]
            }
            stats2 = reloaded.merge_pass0_blueprint(ep2_bp, episode_label="Ep 2")
            self.assertEqual(stats2["entries_added"], 0)
            self.assertEqual(stats2["entries_merged"], 2)

            chun = reloaded.find_matching_entry("Kim Chun-chu")
            self.assertIsNotNone(chun)
            assert chun is not None
            self.assertEqual(chun.target, "ကင်မ်ချွန်းချူး")
            self.assertIn("ဂင်ချွန်းချူး", chun.never_use)
            self.assertIn("김춘출", chun.aliases)

            silla = reloaded.find_matching_entry("Silla")
            self.assertIsNotNone(silla)
            assert silla is not None
            self.assertEqual(silla.target, "ဆီလာ")
            self.assertIn("ရှီလာ", silla.never_use)

    def test_english_name_style_preserved_and_audited(self) -> None:
        glossary = ShowGlossary(series_name="Magi_Sinbad", name_style="english")
        glossary.upsert_entry(
            GlossaryEntry(
                canonical="Sinbad",
                target="Sinbad",
                category="character",
                aliases=["シンドバッド"],
                never_use=["ဆင်ဘတ်"],
                locked=True,
            )
        )

        cues = [
            Cue(1, 0, 2000, "シンドバッド、逃げろ！", "t"),
            Cue(2, 2000, 4000, "Sinbad is here.", "t"),
        ]
        reminders = glossary.batch_reminders(cues)
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["t"], "Sinbad")
        self.assertEqual(reminders[0]["cues"], [1, 2])

        results = {
            1: TranslationResult(index=1, translation="ဆင်ဘတ် ပြေးတော့"),
            2: TranslationResult(index=2, translation="Sinbad ဒီမှာရောက်နေပြီ"),
        }
        changed = glossary.normalize_never_use(results)
        self.assertEqual(changed, [1])
        self.assertEqual(results[1].translation, "Sinbad ပြေးတော့")
        self.assertEqual(glossary.audit_consistency(cues, results), [])

    def test_audit_catches_missing_locked_spelling_for_surgical_repair(self) -> None:
        glossary = ShowGlossary(series_name="Sword_Silence")
        glossary.upsert_entry(
            GlossaryEntry(
                canonical="Yeon Gaesomun",
                target="ယွန်းဂဲဆိုမွန်း",
                category="character",
                aliases=["연개소문", "윤계 소문"],
                locked=True,
            )
        )
        cues = [Cue(1, 0, 2000, "아 윤계 소문 살아있는 한", "t")]
        results = {1: TranslationResult(index=1, translation="အာ ယွန်းခယ်ဆိုမွန်း အသက်ရှင်နေသရွေ့တော့")}
        violations = glossary.audit_consistency(cues, results)
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0]["index"], 1)
        self.assertEqual(violations[0]["issues"][0]["required_target"], "ယွန်းဂဲဆိုမွန်း")

    def test_pronoun_locking_slash_stripping_and_pass2_burmese_pronoun_audit(self) -> None:
        glossary = ShowGlossary(series_name="Sword_Silence")
        # Slash alternatives like "အစ်ကိုတော်/နောင်တော်" must lock to ONE form cleanly
        glossary.upsert_entry(
            GlossaryEntry.from_dict(
                {
                    "canonical": "Kim In-mun",
                    "target": "ဂင်အင်မွန်း",
                    "category": "character",
                    "gender": "male",
                    "self_pronoun": "ကျွန်တော် / ကျနော်",
                    "polite_particle": "ဗျာ",
                }
            )
        )
        glossary.upsert_entry(
            GlossaryEntry.from_dict(
                {
                    "canonical": "Queen Seondeok",
                    "target": "ဆွန်ဒေါ့ဘုရင်မ",
                    "category": "character",
                    "gender": "female",
                    "self_pronoun": "ကျွန်မ",
                    "polite_particle": "ရှင့်",
                }
            )
        )
        glossary.upsert_relationship(
            RelationshipEntry.from_dict(
                {
                    "source": "Kim In-mun",
                    "target": "Kim Beop-min",
                    "relation": "younger brother",
                    "authority": "Subordinate",
                    "speaker_pronoun": "ကျွန်တော်",
                    "listener_address": "နောင်တော် / အစ်ကိုတော်",
                }
            )
        )
        inmun = glossary.find_matching_entry("Kim In-mun")
        assert inmun is not None
        self.assertEqual(inmun.self_pronoun, "ကျွန်တော်")

        rel = glossary.find_relationship("Kim In-mun", "Kim Beop-min")
        assert rel is not None
        self.assertEqual(rel.listener_address, "နောင်တော်")
        self.assertTrue(rel.forbid_informal)

        cues = [
            Cue(1, 0, 2000, "형님 어디 가세요", "t"),
            Cue(2, 2000, 4000, "내가 갈게", "t"),
            Cue(3, 4000, 6000, "신라의 왕으로서", "t"),
            Cue(4, 6000, 8000, "나는 여왕이다", "t"),
            Cue(5, 8000, 10000, "폐하", "t"),
        ]
        results = {
            # Cue 1: drifted address အစ်ကိုတော် instead of locked နောင်တော်!
            1: TranslationResult(index=1, translation="အစ်ကိုတော် ဘယ်သွားမလို့လဲ", speaker="Kim In-mun", listener="Kim Beop-min"),
            # Cue 2: Subordinate used forbidden ငါ + female pronoun ကျွန်မ on male speaker!
            2: TranslationResult(index=2, translation="ငါ သွားမယ် ရှင့်", speaker="Kim In-mun", listener="Kim Beop-min"),
            # Cue 3: Male speaker says ရှင်လာ / အရှင်မင်းကြီး -> MUST NOT false-positive on ရှင် or မင်း!
            3: TranslationResult(index=3, translation="ရှင်လာရဲ့ အရှင်မင်းကြီး ဘုရား", speaker="Kim In-mun", listener="Queen Seondeok"),
            # Cue 4: Female speaker mistakenly used male ကျွန်တော်!
            4: TranslationResult(index=4, translation="ကျွန်တော်က ဘုရင်မပါ", speaker="Queen Seondeok", listener="Kim In-mun"),
            # Cue 5: Clean locked နောင်တော် -> 0 violations!
            5: TranslationResult(index=5, translation="နောင်တော် ဘယ်သွားမလို့လဲ", speaker="Kim In-mun", listener="Kim Beop-min"),
        }

        pv = {v["index"]: [i["kind"] for i in v["issues"]] for v in glossary.audit_pronouns(cues, results, language="Burmese")}
        self.assertEqual(pv[1], ["listener_address_drift"])
        self.assertIn("gender_pronoun_mismatch", pv[2])
        self.assertIn("informal_pronoun_in_subordinate_speech", pv[2])
        self.assertNotIn(3, pv)  # No false positive on ရှင်လာ / အရှင်မင်းကြီး!
        self.assertEqual(pv[4], ["gender_pronoun_mismatch"])
        self.assertNotIn(5, pv)

    def test_universal_pronoun_audit_works_for_thai_spanish_and_custom_languages(self) -> None:
        # 1. Thai target: male speaker using female ค่ะ + subordinate using กู/มึง
        th_glossary = ShowGlossary(series_name="ThaiShow")
        th_glossary.upsert_entry(
            GlossaryEntry(canonical="Non", target="นนท์", category="character", gender="male", self_pronoun="ผม", polite_particle="ครับ")
        )
        th_glossary.upsert_relationship(
            RelationshipEntry(source="Non", target="Kit", relation="employee", authority="Subordinate", speaker_pronoun="ผม", listener_address="คุณ", polite_particle="ครับ", forbid_informal=True)
        )
        th_cues = [Cue(1, 0, 2000, "Wait", "t"), Cue(2, 2000, 4000, "Yes", "t")]
        th_res = {
            1: TranslationResult(index=1, translation="มึงหยุดก่อนค่ะ", speaker="Non", listener="Kit"),
            2: TranslationResult(index=2, translation="ครับ คุณ", speaker="Non", listener="Kit"),
        }
        th_v = {v["index"]: [i["kind"] for i in v["issues"]] for v in th_glossary.audit_pronouns(th_cues, th_res, language="Thai")}
        self.assertIn("gender_pronoun_mismatch", th_v[1])
        self.assertIn("informal_pronoun_in_subordinate_speech", th_v[1])
        self.assertNotIn(2, th_v)

        # 2. Spanish target: subordinate using informal `tú` instead of formal `usted`
        es_glossary = ShowGlossary(series_name="EsShow")
        es_glossary.upsert_relationship(
            RelationshipEntry(source="Ana", target="Director", relation="employee", authority="Subordinate", listener_address="usted", forbid_informal=True)
        )
        es_cues = [Cue(1, 0, 2000, "Can you help?", "t")]
        es_res = {1: TranslationResult(index=1, translation="¿Puedes tú ayudarme?", speaker="Ana", listener="Director")}
        es_v = es_glossary.audit_pronouns(es_cues, es_res, language="Spanish")
        self.assertEqual(len(es_v), 1)
        self.assertEqual(es_v[0]["issues"][0]["kind"], "informal_pronoun_in_subordinate_speech")

        # 3. Any arbitrary language via explicit forbidden_pronouns
        id_glossary = ShowGlossary(series_name="IdShow")
        id_glossary.upsert_relationship(
            RelationshipEntry(source="Budi", target="Boss", relation="employee", authority="Subordinate", speaker_pronoun="saya", listener_address="Bapak", forbidden_pronouns=["gue", "lu"])
        )
        id_cues = [Cue(1, 0, 2000, "I'll do it", "t")]
        id_res = {1: TranslationResult(index=1, translation="Gue kerjain sekarang", speaker="Budi", listener="Boss")}
        id_v = id_glossary.audit_pronouns(id_cues, id_res, language="Indonesian")
        self.assertEqual(len(id_v), 1)

    def test_self_pronoun_drift_audit_and_plural_exclusion(self) -> None:
        glossary = ShowGlossary(series_name="Sword_Silence")
        glossary.upsert_relationship(
            RelationshipEntry(
                source="Kim Beop-min",
                target="Kim In-mun",
                relation="older brother",
                authority="Superior",
                speaker_pronoun="ငါ",
                listener_address="ညီတော်",
            )
        )
        glossary.upsert_relationship(
            RelationshipEntry(
                source="Kim Chun-chu",
                target="Queen Seondeok",
                relation="subordinate",
                authority="Subordinate",
                speaker_pronoun="ကျွန်တော်မျိုး",
                listener_address="အရှင်မင်းကြီး",
                polite_particle="ဘုရား",
            )
        )
        cues = [
            Cue(1, 0, 2000, "내 것이요", "t"),
            Cue(2, 2000, 4000, "우리 고구려를", "t"),
            Cue(3, 4000, 6000, "제가 가겠습니다", "t"),
            Cue(4, 6000, 8000, "소장이 가겠습니다", "t"),
        ]
        results = {
            # Cue 1: Beop-min locked ငါ but wobbled to ကျုပ် -> MUST flag self_pronoun_drift!
            1: TranslationResult(index=1, translation="အခု ဒီလေးက ကျုပ်အပိုင်ပဲ", speaker="Kim Beop-min", listener="Kim In-mun"),
            # Cue 2: Chun-chu uses plural ငါတို့ ("our") -> MUST NOT false-positive on singular self_pronoun_drift!
            2: TranslationResult(index=2, translation="ငါတို့ ရှင်လာနိုင်ငံကို ကာကွယ်ပါမယ် ဘုရား", speaker="Kim Chun-chu", listener="Queen Seondeok"),
            # Cue 3: Chun-chu locked ကျွန်တော်မျိုး but drifted to casual ကျွန်တော် -> MUST flag!
            3: TranslationResult(index=3, translation="ကျွန်တော် သွားပါမယ် ဘုရား", speaker="Kim Chun-chu", listener="Queen Seondeok"),
            # Cue 4: Exact locked ကျွန်တော်မျိုး -> 0 violations!
            4: TranslationResult(index=4, translation="ကျွန်တော်မျိုး သွားပါမယ် ဘုရား", speaker="Kim Chun-chu", listener="Queen Seondeok"),
        }
        pv = {v["index"]: [i["kind"] for i in v["issues"]] for v in glossary.audit_pronouns(cues, results, language="Burmese")}
        self.assertIn("self_pronoun_drift", pv[1])
        self.assertNotIn("self_pronoun_drift", pv.get(2, []))
        self.assertIn("self_pronoun_drift", pv[3])
        self.assertNotIn(4, pv)

    def test_pass0_milestone_status_shift_updates_locked_relationship_only_with_valid_evidence(self) -> None:
        glossary = ShowGlossary(series_name="Sword_Silence")
        glossary.upsert_relationship(
            RelationshipEntry(
                source="Kim In-mun",
                target="Kim Beop-min",
                relation="younger brother",
                authority="Subordinate",
                speaker_pronoun="ကျွန်တော်",
                listener_address="နောင်တော်",
                locked=True,
            )
        )

        # Invalid update (no evidence_cue in valid_cue_indices) -> ignored!
        stats_bad = glossary.merge_pass0_blueprint(
            {
                "relationship_updates": [
                    {
                        "source": "Kim In-mun",
                        "target": "Kim Beop-min",
                        "relation": "subject to king",
                        "authority": "Subordinate",
                        "speaker_pronoun": "ကျွန်တော်မျိုး",
                        "listener_address": "အရှင်မင်းကြီး",
                        "evidence_cue": 9999,
                        "reason": "Coronation",
                    }
                ]
            },
            valid_cue_indices={1, 2, 3},
        )
        self.assertEqual(stats_bad["status_shifts"], [])
        rel_before = glossary.find_relationship("Kim In-mun", "Kim Beop-min")
        assert rel_before is not None
        self.assertEqual(rel_before.listener_address, "နောင်တော်")

        # Valid milestone with real evidence_cue -> updates locked relationship cleanly!
        stats_ok = glossary.merge_pass0_blueprint(
            {
                "relationship_updates": [
                    {
                        "source": "Kim In-mun",
                        "target": "Kim Beop-min",
                        "relation": "subject to king",
                        "authority": "Subordinate",
                        "speaker_pronoun": "ကျွန်တော်မျိုး",
                        "listener_address": "အရှင်မင်းကြီး",
                        "polite_particle": "ဘုရား",
                        "evidence_cue": 2,
                        "reason": "Kim Beop-min is crowned King Munmu",
                    }
                ]
            },
            valid_cue_indices={1, 2, 3},
        )
        self.assertEqual(len(stats_ok["status_shifts"]), 1)
        rel_after = glossary.find_relationship("Kim In-mun", "Kim Beop-min")
        assert rel_after is not None
        self.assertEqual(rel_after.speaker_pronoun, "ကျွန်တော်မျိုး")
        self.assertEqual(rel_after.listener_address, "အရှင်မင်းကြီး")
        self.assertEqual(rel_after.polite_particle, "ဘုရား")

    def test_generic_kinship_and_titles_never_hijack_character_aliases(self) -> None:
        entry = GlossaryEntry.from_dict(
            {
                "canonical": "Tae-hyung",
                "target": "ထယ်ဟျောင်း",
                "category": "character",
                "aliases": ["Oppa", "오빠", "태형", "CEO", "Nuna", "형님", "황제 폐하"],
            }
        )
        # Only actual name alias '태형' survives; generic kinship/honorific/title words are stripped!
        self.assertEqual(entry.aliases, ["태형"])

        # For category='title', generic titles ARE allowed cleanly
        title_entry = GlossaryEntry.from_dict(
            {
                "canonical": "CEO",
                "target": "သူဌေး",
                "category": "title",
                "aliases": ["사장님", "Sajang-nim"],
            }
        )
        self.assertIn("사장님", title_entry.aliases)


if __name__ == "__main__":
    unittest.main()
