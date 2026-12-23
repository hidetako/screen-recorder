"""python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import numpy as np

import app
import recorder
import transcribe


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

    def test_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            txt, srt = transcribe.write_outputs(Path(d) / "a.b.mp4", [(3661.5, 3662.25, "テスト")])
            self.assertEqual(txt.name, "a.b.txt")
            self.assertIn("[01:01:01] テスト", txt.read_text("utf-8-sig"))
            self.assertIn("01:01:01,500 --> 01:01:02,250", srt.read_text("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
