"""python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import numpy as np

import app
import overlay
import recorder
import transcribe
import updater


class Units(unittest.TestCase):
    def test_region_on_second_monitor(self):
        mons = [(0, 0, 1920, 1080), (-1280, 0, 0, 1024)]
        self.assertEqual(app.region_to_monitor((-1300, 10, -300, 500), mons), (2, (0, 10, 980, 500)))
        self.assertIsNone(app.region_to_monitor((5000, 0, 5100, 100), mons))

    def test_fit_keeps_output_size(self):
        img = np.full((1080, 1920, 4), 255, np.uint8)
        out = recorder.fit(img, 800, 800)
        self.assertEqual(out.shape, (800, 800, 4))
        self.assertEqual(out[0, 400, 0], 0)
        self.assertEqual(out[400, 400, 0], 255)

    def test_fit_is_always_contiguous(self):
        """横幅が奇数の画面で録画が丸ごと失敗した不具合の再発防止"""
        for w in (400, 401):
            for h in (300, 301):
                out = recorder.fit(np.zeros((h, w, 4), np.uint8), w & ~1, h & ~1)
                self.assertTrue(out.flags["C_CONTIGUOUS"], (w, h))
                self.assertEqual(len(bytes(out.data)), (w & ~1) * (h & ~1) * 4)

    def test_output_size(self):
        self.assertEqual(recorder.output_size(1920, 1080), (1920, 1080))
        self.assertEqual(recorder.output_size(5120, 1440), (3840, 1080))
        w, h = recorder.output_size(4097, 4097)
        self.assertTrue(w <= 3840 and h <= 2160 and w % 2 == 0 and h % 2 == 0)

    def test_frame_surrounds_target_and_stays_on_screen(self):
        screen = (0, 0, 1920, 1080)
        for r in overlay.frame_rects((100, 100, 500, 400), screen):
            self.assertFalse(overlay.overlaps(r, (100, 100, 500, 400)))
        for x, y, w, h in overlay.frame_rects(screen, screen):
            self.assertTrue(x >= 0 and y >= 0 and x + w <= 1920 and y + h <= 1080)

    def test_versions(self):
        self.assertTrue(updater.is_newer("1.0.10", "1.0.9"))
        self.assertFalse(updater.is_newer("1.0.3", "1.0.3"))
        self.assertFalse(updater.is_newer("1.0.2", "1.0.3"))
        for bad in ("latest", "1.0", "1.0.3-beta", "../../x", ""):
            self.assertFalse(updater.is_newer(bad, "1.0.0"))

    def test_expected_hash(self):
        name = updater.setup_name("1.2.3")
        self.assertEqual(updater.expected_hash("a" * 64 + "  " + name + "\n", name), "a" * 64)
        for bad in ("", "a" * 63 + "  " + name, "a" * 64 + "  other.exe"):
            with self.assertRaises(updater.UpdateError):
                updater.expected_hash(bad, name)

    def test_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            txt, srt = transcribe.write_outputs(Path(d) / "a.b.mp4", [(3661.5, 3662.25, "テスト")])
            self.assertEqual(txt.name, "a.b.txt")
            self.assertIn("[01:01:01] テスト", txt.read_text("utf-8-sig"))
            self.assertIn("01:01:01,500 --> 01:01:02,250", srt.read_text("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
