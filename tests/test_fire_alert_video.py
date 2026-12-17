"""Offline checks for sampling, clip-level accounting and sealed replay checkpoints."""
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

from scripts import fire_alert_video as video


class AlertVideo(unittest.TestCase):
    def test_exposure_spacing_uses_pts_not_frame_count(self):
        # Start off zero, miss an exposure, then retain the half-second boundary.
        times = [9000, 9499, 9500, 11111, 11500, 11611]
        self.assertEqual(video.cadence(times, "1/1000"),
                         {0: 0.0, 2: .5, 3: 2.111, 5: 2.611})
        self.assertEqual(video.cadence(list(range(31)), "1001/30000"),
                         {0: 0.0, 15: .5005, 30: 1.001})

    def test_duplicate_backward_or_invalid_timestamps_stop_sampling(self):
        for times, scale in [([], "1"), ([1, 1], "1"), ([2, 1], "1"),
                             ([0, True], "1"), ([0, .5], "1"), ([0, 1], "0")]:
            with self.subTest(times=times, scale=scale), self.assertRaises(ValueError):
                video.cadence(times, scale)

    def test_follow_up_and_alarm_times_are_distinct_per_clip(self):
        manifest = [dict(sha256="a", category="pos", file="smoke.avi"),
                    dict(sha256="b", category="neg", file="cloud.avi")]
        clips = [dict(key="a", rows=[
            dict(at=0., alarm=False, follow=True, primary=.2),
            dict(at=.5, alarm=True, follow=False, primary=.6),
            dict(at=2., alarm=True, follow=True, primary=.8)]),
            dict(key="b", rows=[dict(at=0., alarm=False, follow=False, primary=.1)])]
        self.assertEqual(video.report(clips, manifest), [
            dict(file="smoke.avi", category="pos", samples=3, first=.5, follow=0.,
                 alerts=2, max_score=.8),
            dict(file="cloud.avi", category="neg", samples=1, first=None, follow=None,
                 alerts=0, max_score=.1)])
        with self.assertRaisesRegex(ValueError, "Different clip"):
            video.report(clips[::-1], manifest)
        with self.assertRaises(ValueError):
            video.report(clips[:1], manifest)

    def test_sealed_plan_only_allows_identical_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "plan.json"
            digest = video.save(target, {"threshold": .5, "model": "a"})
            self.assertEqual(video.save(target, {"model": "a", "threshold": .5}), digest)
            with self.assertRaisesRegex(ValueError, "Sealed result changed"):
                video.save(target, {"model": "a", "threshold": .4})
            video.checked(target, digest)

    @patch.dict(sys.modules, {"cv2": ModuleType("cv2")})
    def test_resume_checks_archive_plan_and_exact_exposure_indices_before_decode(self):
        # The empty codec module prevents a silent re-decode on a bad receipt.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, times = root / "clip.avi", root / "pts.json"
            source.write_bytes(b"sealed fixture")
            key = sha256(source.read_bytes()).hexdigest()
            row = dict(file=source.name, sha256=key, time_base="1/10",
                       pts_file=times.name, pts_sha256=video.save(times, [0, 4, 5]))
            target = root / (key + ".json")
            record = dict(plan="frozen", key=key, rows=[{"frame": 0}, {"frame": 2}])
            target.with_suffix(".sha").write_text(video.save(target, record))
            job = (root, root, row, "frozen")
            self.assertEqual(video.replay(job), record)
            with self.assertRaisesRegex(ValueError, "Different checkpoint"):
                video.replay((*job[:3], "new plan"))
            with self.assertRaisesRegex(ValueError, "Different checkpoint"):
                video.replay((root, root, dict(row, time_base="1/2"), "frozen"))
            for path in (source, times, target):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.subTest(file=path.name), self.assertRaisesRegex(
                        ValueError, "Changed archive object"):
                    video.replay(job)
                path.write_bytes(original)
