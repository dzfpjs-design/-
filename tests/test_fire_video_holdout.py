import os
import tempfile
import unittest
from pathlib import Path

from scripts.fire_video_holdout import check_frames, verify


def frames(stamp=40, second="b"):
    return (
        "#tb 0: 1/1000\n"
        f"0, 7, 7, 33, 120, {'a' * 64}\n"
        f"0, {stamp}, {stamp}, 33, 120, {second * 64}\n"
    )


class TestFireVideoHoldout(unittest.TestCase):
    clip = {"time_base": "1/1000", "frames": 2, "first_pts": 7, "last_pts": 40}

    def test_preserves_nonzero_start_and_rejects_duplicates(self):
        seen = set()
        check_frames(frames(), self.clip, seen)
        self.assertEqual(len(seen), 2)
        with self.assertRaisesRegex(ValueError, "重复帧"):
            check_frames(frames(), self.clip, seen)
        with self.assertRaisesRegex(ValueError, "重复帧"):
            check_frames(frames(second="a"), self.clip, set())

    def test_bad_clock_or_truncation_does_not_reserve_frames(self):
        for invalid in (
            frames(7), frames(41), frames().replace("1/1000", "1/30"),
            frames().split("0, 40")[0], frames(second="z"),
        ):
            seen = set()
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                check_frames(invalid, self.clip, seen)
            self.assertFalse(seen)

    def test_manifest_trust_anchor_is_not_supplied_by_corpus(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "manifest.json").write_bytes(b'{"clips":[]}')
            with self.assertRaisesRegex(ValueError, "校验失败"):
                verify(root)

    @unittest.skipUnless(os.getenv("GA_FIRE_VIDEO_HOLDOUT"), "需要私有原片库")
    def test_sealed_originals(self):
        self.assertEqual(verify(Path(os.environ["GA_FIRE_VIDEO_HOLDOUT"])), (6, 4591))
