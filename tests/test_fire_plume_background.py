"""Causal fixed-view contrast and replay policy tests with isolated synthetic arrays."""

import unittest
from unittest.mock import patch

try:
    import numpy as np
    from scripts import fire_plume_background as bg
    from scripts import fire_plume_background_assess as study
    from scripts import fire_plume_background_replay as replay
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs offline computer vision packages") from exc


def series(start=0, count=23):
    return [
        dict(
            site="s",
            group="a",
            event="e",
            watch=str(i),
            stamp=start + i * 60,
            size=[1920, 1080],
        )
        for i in range(count)
    ]


class FixedView(unittest.TestCase):
    def test_no_self_or_future_or_other_camera(self):
        rows = series()
        self.assertEqual(bg.windows(rows)[-1], [16, 11, 6])
        interleaved = []
        for r in rows:
            interleaved.extend([r, dict(r, group="b", watch="b" + r["watch"])])
        plan = bg.windows(interleaved)
        self.assertEqual(plan[-2], [32, 22, 12])
        self.assertEqual(plan[-1], [33, 23, 13])
        self.assertEqual(bg.windows(interleaved[:-2]), plan[:-2])
        reversed_rows = rows[::-1]
        self.assertEqual(bg.windows(reversed_rows)[0], [6, 11, 16])

    def test_breaks_and_repeats(self):
        for key, val in (
            ("size", [960, 640]),
            ("site", "t"),
            ("event", "f"),
            ("stamp", 2100),
        ):
            rows = series()
            rows[-1][key] = val
            self.assertEqual(bg.windows(rows)[-1], [])
        for field in ("watch", "stamp"):
            rows = series()
            rows[-1][field] = rows[-2][field]
            with self.assertRaises(ValueError):
                bg.windows(rows)
        # All bands need actual images, including the oldest band.
        self.assertEqual(bg.earlier([(0, 1), (300, 2), (600, 3)], 840), [3, 2, 1])
        self.assertEqual(bg.earlier([(300, 2), (600, 3)], 840), [])

    def test_robust_local_change(self):
        zeros = np.zeros((128, 192), np.int16)
        prior = [zeros] * 3
        self.assertTrue((bg.contrast(zeros, prior, 4.0) == 128).all())
        now = zeros.copy()
        now[32:80, 70:120] = 10
        high = bg.contrast(now, prior, 4.0)
        low = bg.contrast(now, [zeros, zeros + 9, zeros - 9], 4.0)
        self.assertGreater(high[40, 90], low[40, 90])
        self.assertGreater(low[40, 90], 128)
        self.assertLess(bg.contrast(-now, prior, 4.0)[40, 90], 128)
        a = np.full((90, 200), 80, np.uint8)
        np.testing.assert_array_equal(bg.local(a), bg.local(a + 24))

    def test_reject_motion_without_partial_overwrite(self):
        initial = np.zeros(bg.site.SHAPE, dtype=np.uint8)
        scene = (initial[:, :, 0], initial[::2, ::2, 0], initial[:, :, 1])
        identity = np.eye(2, 3, dtype=np.float32)
        changed = initial.copy()
        with patch.object(bg, "shift", side_effect=[identity, None, identity]):
            self.assertEqual(bg.inject(changed, scene, [scene] * 3), "unaligned")
        np.testing.assert_array_equal(changed, initial)
        with patch.object(bg, "shift", return_value=identity):
            self.assertEqual(bg.inject(changed, scene, [scene] * 3), "extended")
        self.assertTrue((changed[:, :, :6] == 0).all())
        self.assertTrue((changed[0] == 0).all())
        self.assertTrue((changed[40, 90, 6:] == 128).all())

    def test_recovery_requires_original_history_and_usable_state(self):
        class Camera:
            long = [[1, 2, 3]]
            meta = rows = []

        record = dict(state="ok", mode="extended", history=[1, 2, 3])
        with patch.object(replay.prior, "validate", return_value=[record]):
            replay.check({}, Camera, 0, "p", "timeline")
            for key, value in (
                ("mode", "short"),
                ("state", "alignment"),
                ("history", [1, 2, 8]),
            ):
                with patch.object(
                    replay.prior,
                    "validate",
                    return_value=[dict(record, **{key: value})],
                ):
                    with self.assertRaises(ValueError):
                        replay.check({}, Camera, 0, "p", "timeline")

    def test_enclosing_a_plume_is_not_necessarily_correct_localization(self):
        truth = [0.10, 0.10, 0.20, 0.20]
        mark = [0.01, 0.01, 0.30, 0.30]
        self.assertAlmostEqual(study.coverage(mark, truth), 1.0)
        self.assertFalse(study._located(mark, [truth]))
        self.assertEqual(study.coverage(None, truth), 0.0)
        self.assertAlmostEqual(study.coverage([0.15, 0.10, 0.25, 0.20], truth), 0.5)
