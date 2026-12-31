"""Tests for SRT/VTT/ASS parsing, alignment, export, and structural verification."""

from pathlib import Path
import tempfile
import unittest

from subtranslate.models import Cue, TranslationResult
from subtranslate.subtitles import align_secondary, export_subtitles, parse_subtitles, verify_subtitles


class TestSubtitles(unittest.TestCase):
    def test_srt_roundtrip_and_burmese_punctuation_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            src = tmp_path / "ep1.srt"
            src.write_text(
                "1\n00:00:01,000 --> 00:00:03,000\nHello there?\n\n"
                "2\n00:00:04,000 --> 00:00:06,500\n<i>Watch out!</i>\n",
                encoding="utf-8",
            )
            cues = parse_subtitles(src)
            self.assertEqual(len(cues), 2)

            results = {
                1: TranslationResult(index=1, translation="နေကောင်းလား?"),
                2: TranslationResult(index=2, translation="<i>သတိထားပါ။!</i>"),
            }

            out_strip = tmp_path / "out_strip.srt"
            export_subtitles(cues, results, out_strip, "Burmese", formats=["srt", "vtt"], strip_burmese_punctuation=True)
            text_strip = out_strip.read_text(encoding="utf-8")
            self.assertNotIn("?", text_strip)
            self.assertNotIn("။", text_strip)
            self.assertNotIn("!", text_strip)
            self.assertIn("နေကောင်းလား", text_strip)
            report = verify_subtitles(src, out_strip, language="Burmese", strip_burmese_punctuation=True)
            self.assertTrue(report["structurally_valid"])

            out_keep = tmp_path / "out_keep.srt"
            export_subtitles(cues, results, out_keep, "Burmese", formats=["srt"], strip_burmese_punctuation=False)
            text_keep = out_keep.read_text(encoding="utf-8")
            self.assertIn("နေကောင်းလား?", text_keep)
            report_keep = verify_subtitles(src, out_keep, language="Burmese", strip_burmese_punctuation=False)
            self.assertTrue(report_keep["structurally_valid"])

    def test_vtt_in_memory_parse_creates_no_temp_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            vtt = tmp_path / "sample.vtt"
            vtt.write_text(
                "WEBVTT\n\n00:01.000 --> 00:03.500\nFirst line\n\n00:04.000 --> 00:06.000\nSecond line\n",
                encoding="utf-8",
            )
            cues = parse_subtitles(vtt)
            self.assertEqual(len(cues), 2)
            self.assertEqual(cues[0].start_ms, 1000)
            self.assertEqual(list(tmp_path.iterdir()), [vtt])

    def test_ass_override_protection_and_export_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            ass = tmp_path / "ep1.ass"
            ass.write_text(
                "[Script Info]\nTitle: Test\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Comment: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,ignore comment\n"
                "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\pos(100,200)}m 0 0 l 10 10 20 20\n"
                "Dialogue: 0,0:00:03.50,0:00:06.00,Default,,0,0,0,,{\\i1}Hello{\\i0}\n",
                encoding="utf-8",
            )
            cues = parse_subtitles(ass)
            self.assertEqual(len(cues), 1)
            self.assertIn("⟦ASS_TAG_0⟧", cues[0].text)

            out_ass = tmp_path / "ep1_MY.ass"
            results = {1: TranslationResult(index=1, translation="⟦ASS_TAG_0⟧မင်္ဂလာပါ⟦ASS_TAG_1⟧")}
            export_subtitles(cues, results, out_ass, "Burmese", formats=["ass"], source_path=ass)

            rendered = out_ass.read_text(encoding="utf-8")
            self.assertIn("Comment: 0,0:00:00.00", rendered)
            self.assertIn("{\\pos(100,200)}m 0 0 l 10 10 20 20", rendered)
            self.assertIn("Dialogue: 0,0:00:03.50,0:00:06.00,Default,,0,0,0,,{\\i1}မင်္ဂလာပါ{\\i0}", rendered)
            self.assertNotIn("Dialogue:  0,", rendered)

    def test_secondary_alignment_positive_overlap_only(self) -> None:
        primary = [
            Cue(1, 1000, 3000, "Hi", "00:00:01,000 --> 00:00:03,000"),
            Cue(2, 3000, 5000, "Bye", "00:00:03,000 --> 00:00:05,000"),
        ]
        secondary = [
            Cue(1, 1000, 3000, "안녕", "00:00:01,000 --> 00:00:03,000"),
            Cue(2, 3000, 5000, "잘 가", "00:00:03,000 --> 00:00:05,000"),
        ]
        aligned = align_secondary(primary, secondary)
        self.assertEqual(aligned[1], ["안녕"])
        self.assertEqual(aligned[2], ["잘 가"])


if __name__ == "__main__":
    unittest.main()
