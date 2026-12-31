"""Tests for storyboard contact sheet stitching and multimodal prompt formatting."""

from pathlib import Path
import tempfile
import unittest

from PIL import Image

from subtranslate.media import compose_storyboard_grid
from subtranslate.models import Cue
from subtranslate.prompts import build_worker_user_content


class TestMediaStoryboard(unittest.TestCase):
    def test_compose_storyboard_grid_six_tiles_and_prompt_caption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tiles: list[tuple[int, Path]] = []
            for idx, cue_num in enumerate((12, 17, 21, 25, 29, 33)):
                frame_path = tmp / f"f_{cue_num}.jpg"
                Image.new("RGB", (320, 180), color=(30 * idx, 80, 140)).save(frame_path, "JPEG")
                tiles.append((cue_num, frame_path))

            grid = compose_storyboard_grid(tiles, tmp / "grid.jpg", tile_width=320, tile_height=180)
            self.assertTrue(grid.exists())
            with Image.open(grid) as img:
                # 6 tiles -> 3 columns x 2 rows = 960x360
                self.assertEqual(img.size, (960, 360))

            cues = [Cue(12, 0, 2000, "Line 12", "t"), Cue(17, 2000, 4000, "Line 17", "t")]
            parts = build_worker_user_content(
                cues,
                frame_images=[{"path": grid, "cues": [12, 17], "storyboard_tiles": [12, 17, 21, 25, 29, 33]}],
            )
            self.assertIsInstance(parts, list)
            assert isinstance(parts, list)
            # Only ONE image_url part for all 6 sampled frames!
            image_parts = [p for p in parts if p.get("type") == "image_url"]
            self.assertEqual(len(image_parts), 1)
            captions = " ".join(p.get("text", "") for p in parts if p.get("type") == "text")
            self.assertIn("#12, #17, #21, #25, #29, #33", captions)


if __name__ == "__main__":
    unittest.main()
