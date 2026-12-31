"""Tests for CLI commands, comma-safe rule handling, and legacy show migration."""

import json
from pathlib import Path
import tempfile
import unittest

from subtranslate.cli import main
from subtranslate.show_vault import ShowVault, migrate_legacy_show


class TestCliAndMigration(unittest.TestCase):
    def test_cli_show_preserves_commas_in_rules_and_glossary_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            shows_dir = Path(td) / "shows"
            rule = "Keep all proper character names in English alphabets (e.g., Sinbad, Yunan, Esra, Badr) instead of transliterating them."

            rc = main(
                [
                    "show",
                    "Magi Sinbad",
                    "--shows-dir",
                    str(shows_dir),
                    "--source-lang",
                    "ja",
                    "--name-style",
                    "english",
                    "--add-rule",
                    rule,
                ]
            )
            self.assertEqual(rc, 0)

            vault = ShowVault(shows_dir / "Magi_Sinbad")
            self.assertEqual(vault.profile.name_style, "english")
            self.assertEqual(vault.profile.custom_instructions, [rule])

            rc_set = main(
                [
                    "glossary",
                    "Magi Sinbad",
                    "set",
                    "Sinbad",
                    "Sinbad",
                    "--category",
                    "character",
                    "--gender",
                    "male",
                    "--self-pronoun",
                    "ကျွန်တော်",
                    "--polite-particle",
                    "ဗျာ",
                    "--alias",
                    "シンドバッド",
                    "--never-use",
                    "ဆင်ဘတ်",
                    "--shows-dir",
                    str(shows_dir),
                ]
            )
            self.assertEqual(rc_set, 0)

            rc_rel = main(
                [
                    "glossary",
                    "Magi Sinbad",
                    "rel",
                    "Sinbad",
                    "Badr",
                    "--relation",
                    "son",
                    "--authority",
                    "Subordinate",
                    "--self-pronoun",
                    "သား",
                    "--address",
                    "အဖေ",
                    "--polite-particle",
                    "ဗျာ",
                    "--shows-dir",
                    str(shows_dir),
                ]
            )
            self.assertEqual(rc_rel, 0)

            vault2 = ShowVault(shows_dir / "Magi_Sinbad")
            entry = vault2.glossary.find_matching_entry("Sinbad")
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertEqual(entry.target, "Sinbad")
            self.assertEqual(entry.gender, "male")
            self.assertEqual(entry.self_pronoun, "ကျွန်တော်")
            self.assertIn("シンドバッド", entry.aliases)
            self.assertIn("ဆင်ဘတ်", entry.never_use)
            rel = vault2.glossary.find_relationship("Sinbad", "Badr")
            self.assertIsNotNone(rel)
            assert rel is not None
            self.assertEqual(rel.speaker_pronoun, "သား")
            self.assertEqual(rel.listener_address, "အဖေ")
            self.assertTrue(rel.forbid_informal)

    def test_migrate_legacy_show_repairs_comma_rules_and_drops_auto_face_spam(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            legacy_show = tmp_path / "old_shows" / "Magi_-_Sinbad_no_Bouken"
            legacy_show.mkdir(parents=True)
            (legacy_show / "metadata.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "series_name": "Magi_-_Sinbad_no_Bouken",
                        "genre": ["Action", "Fantasy"],
                        "era_setting": "Classical Fantasy",
                        "synopsis": "A young boy named Sinbad.",
                        "translation_rules": [
                            "Keep all proper character names in English alphabets (e.g.",
                            "Sinbad",
                            "Yunan",
                            "Esra",
                            "Badr) instead of transliterating them into Burmese script.",
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (legacy_show / "characters.txt").write_text(
                "\n".join(f"AUTO_FACE | facenet_{i:03d} | name=unknown | rank=unknown" for i in range(200)),
                encoding="utf-8",
            )

            legacy_out = tmp_path / "old_output" / "Magi - Sinbad no Bouken"
            legacy_out.mkdir(parents=True)
            (legacy_out / "Magi - Sinbad no Bouken Ep 1_character_names.txt").write_text(
                "# Character names\nname=Sinbad | target=Sinbad | variants=ဆင်ဘတ် | reviewed=no | cues=none\n",
                encoding="utf-8",
            )

            target_shows = tmp_path / "new_shows"
            summary = migrate_legacy_show(legacy_show, target_shows, legacy_out)

            self.assertEqual(summary["name_style"], "english")
            self.assertEqual(summary["rules_count"], 1)
            self.assertEqual(summary["entries_imported"], 1)

            vault = ShowVault(target_shows / "Magi_-_Sinbad_no_Bouken")
            self.assertEqual(
                vault.profile.custom_instructions,
                [
                    "Keep all proper character names in English alphabets (e.g., Sinbad, Yunan, Esra, Badr) instead of transliterating them into Burmese script."
                ],
            )
            self.assertEqual(len(vault.glossary.entries), 1)
            self.assertEqual(vault.glossary.entries[0].canonical, "Sinbad")
            self.assertEqual(vault.glossary.entries[0].never_use, ["ဆင်ဘတ်"])


if __name__ == "__main__":
    unittest.main()
