"""Tests for scene-gap and split-sentence batching."""

import unittest

from subtranslate.batching import build_dialogue_batches, heuristic_split_pairs
from subtranslate.models import Cue


class TestBatching(unittest.TestCase):
    def test_scene_gap_batching_reduces_calls_dramatically(self) -> None:
        cues = []
        t = 0
        for i in range(1, 601):
            if i > 1 and i % 90 == 1:
                t += 15_000
            cues.append(Cue(i, t, t + 1800, f"Dialogue {i}.", "00:00:00,000 --> 00:00:01,800"))
            t += 2200

        batches = build_dialogue_batches(cues, batch_size=30, max_seconds=180.0, scene_gap=10.0)
        self.assertGreaterEqual(len(batches), 18)
        self.assertLessEqual(len(batches), 28)
        self.assertEqual(sum(len(b) for b in batches), 600)

    def test_split_sentence_kept_in_same_batch_and_never_crashes_at_cap(self) -> None:
        cues = [
            Cue(1, 0, 1500, "Although we marched to the gate and", "t"),
            Cue(2, 1800, 3200, "the soldiers were exhausted...", "t"),
            Cue(3, 3500, 5000, "we prevailed.", "t"),
            Cue(4, 20_000, 22_000, "Next scene begins.", "t"),
        ]
        pairs = heuristic_split_pairs(cues)
        self.assertIn((1, 2), pairs)
        self.assertIn((2, 3), pairs)
        batches = build_dialogue_batches(cues, batch_size=2, max_batch_size=5, scene_gap=10.0, forced_pairs=pairs)
        self.assertEqual([c.index for c in batches[0]], [1, 2, 3])
        self.assertEqual([c.index for c in batches[1]], [4])

        chain = [Cue(i, i * 1000, i * 1000 + 800, f"Part {i} and", "t") for i in range(1, 25)]
        chain_batches = build_dialogue_batches(
            chain, batch_size=5, max_batch_size=8, forced_pairs=heuristic_split_pairs(chain)
        )
        self.assertTrue(all(len(b) <= 8 for b in chain_batches))
        self.assertEqual(sum(len(b) for b in chain_batches), 24)


if __name__ == "__main__":
    unittest.main()
