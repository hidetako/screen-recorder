"""python -m unittest discover tests"""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import numpy as np

import app
import overlay
import recorder
import schedule
import transcribe
import updater
import videopart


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

    def test_schedule_times(self):
        now = datetime(2026, 12, 31, 18, 40, 30)
        at = lambda v: schedule.start_at(schedule.AT, v, now)
        self.assertEqual(at("19:30"), datetime(2026, 12, 31, 19, 30))
        for same in ("１９：３０", "1930", "19時30分", " 19:30 "):
            self.assertEqual(at(same), at("19:30"))
        self.assertEqual(at("18:40"), datetime(2027, 1, 1, 18, 40))     # 過ぎた時刻は翌日
        self.assertEqual(schedule.start_at(schedule.AFTER, "２０", now), datetime(2026, 12, 31, 19, 0, 30))
        self.assertIsNone(schedule.start_at(schedule.NOW, "x", now))
        # 終了時刻は開始より後の最初の時刻（日付をまたぐ）
        self.assertEqual(schedule.stop_at(schedule.UNTIL, "0:15", at("23:00")), datetime(2027, 1, 1, 0, 15))
        self.assertEqual(schedule.stop_at(schedule.FOR, "90", at("19:30")), datetime(2026, 12, 31, 21, 0))
        for bad in ("", "25:00", "19:60", "7", "abc", "-5", "19:3"):
            with self.assertRaises(schedule.ScheduleError):
                at(bad)
        for bad in ("", "0", "1.5", "-3", "1441", "1時間"):
            with self.assertRaises(schedule.ScheduleError):
                schedule.stop_at(schedule.FOR, bad, now)

    def test_schedule_words(self):
        now = datetime(2026, 12, 31, 18, 40)
        start, stop = datetime(2026, 12, 31, 19, 30), datetime(2026, 12, 31, 21, 0)
        self.assertEqual(schedule.describe(start, stop, now),
                         "19:30 に開始（50分後） → 21:00 に終了（録画 1時間30分）")
        self.assertIsNone(schedule.doubts(start, stop, now))
        self.assertIn("明日", schedule.doubts(datetime(2027, 1, 1, 18, 30), None, now))
        self.assertIn("23時間", schedule.doubts(start, datetime(2027, 1, 1, 18, 30), now))

    def test_find_moving_part(self):
        """サイト風の白い画面の中で、四角い動画の部分を見つける"""
        rng = np.random.default_rng(0)
        page = np.full((860, 1300, 4), 255, np.uint8)
        page[600:640, 40:700] = 90
        noise = np.kron(rng.integers(0, 200, (61, 108, 4), np.uint8), np.ones((8, 8, 1), np.uint8))
        frames = []
        for i in range(12):
            f = page.copy()
            f[76:560, 20:880] = np.roll(noise, i * 24, 1)[:484, :860]
            frames.append(f)
        found = videopart.find_moving(frames)
        for got, want in zip(found, (20, 76, 880, 560)):
            self.assertLessEqual(abs(got - want), 4, found)
        self.assertIsNone(videopart.find_moving([page] * 12))

    def test_clip(self):
        self.assertEqual(videopart.clip((-10, 5, 500, 900), (400, 300)), (0, 5, 400, 300))
        self.assertIsNone(videopart.clip((390, 0, 500, 300), (400, 300)))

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
