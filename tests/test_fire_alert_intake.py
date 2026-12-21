from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import fire_alert_intake as intake


class CameraClock(TestCase):
    def test_original_clock_brackets_even_when_pts_look_continuous(self):
        for key, stamp, reported, pair, gap, distinct in [
            (174178003, "2024-07-22 13:30:35", "2024-07-22 21:34:00", [331, 332], 45, 14),
            (174177271, "2025-08-20 13:30:07", "2025-08-20 21:16:37", [259, 260], 50, 12),
        ]:
            row = intake.bracket(datetime.fromisoformat(stamp).replace(tzinfo=intake.PACIFIC),
                                 datetime.fromisoformat(reported).replace(tzinfo=timezone.utc),
                                 range(500), Fraction(1, 30), *intake.CLOCKS[key])
            self.assertEqual((row["adjacent"], row["gap_seconds"], row["displayed_seconds"]),
                             (pair, gap, distinct))
            self.assertLess(row["playback_seconds"], 1)
            self.assertGreater(row["overlay_seconds"], 180)

    def test_missing_frames_reordered_clock_or_no_strict_interval(self):
        first = datetime(2024, 7, 22, 13, tzinfo=intake.PACIFIC)
        when = first.replace(hour=14)
        for index, stamps in [(0, "135957 135956 140004"), (0, "140000 140001"),
                              (2, "135959 140001"), (0, "135900 135900")]:
            with self.assertRaises(ValueError):
                intake.bracket(first, when, range(3), Fraction(1, 30), index, stamps)

    def test_foreign_video_rejected_before_decode(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            (folder/"A.ogg").write_bytes(b"OggS")
            facts = dict(size=4, url="A.ogg", sha1="1"*40)
            with self.assertRaisesRegex(ValueError, "Original changed"):
                intake.video(folder, dict(title="File:A.ogg", imageinfo=[facts]))
            with self.assertRaisesRegex(ValueError, "Title mismatch"):
                intake.video(folder, dict(title="File:B.ogg", imageinfo=[facts]))
