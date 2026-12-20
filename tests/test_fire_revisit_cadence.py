"""Synthetic observation-clock and deduplication checks. No field footage."""

from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace
import unittest

try:
    import numpy as np
    from scripts import fire_revisit_cadence as review
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL"):
        raise
    raise unittest.SkipTest("requires the smoke image environment") from exc

A = (0.1, 0.1, 0.3, 0.3)
B = (0.14, 0.1, 0.34, 0.3)
C = (0.7, 0.7, 0.9, 0.9)


def make(t, box=A, score=0.3, camera="v"):
    return review.SmokeFrame(
        "test",
        "camera",
        camera,
        sha256(str(t).encode()).hexdigest(),
        review.EPOCH + timedelta(seconds=t),
        score,
        box,
        0.01,
        None,
    )


class Cadence(unittest.TestCase):
    def test_boundary(self):
        self.assertTrue(review.usable("pos05", 35))
        self.assertFalse(review.usable("pos05", 36))
        self.assertFalse(review.usable("pos05", 510))
        self.assertTrue(review.usable("pos06", 36))

    def test_strictly_forward_and_inclusive_deadline(self):
        views = [
            SimpleNamespace(observation=make(t, A if not t else B))
            for t in [0, 0.25, 2, 10, 60, 60.01]
        ]
        for wait, j in ((2, 2), (5, 3), (10, 3), (30, 4)):
            self.assertEqual(
                review.choose(views, 0, wait, lambda j: True), (j, "supported")
            )
        self.assertEqual(review.choose(views, 0, 0, lambda j: False), (1, "too_soon"))
        self.assertEqual(
            review.choose(views, 0, 2, lambda j: j == 5), (None, "incomparable")
        )
        self.assertEqual(review.choose(views, 4, 2, lambda j: True), (None, "no_next"))
        with self.assertRaises(ValueError):
            review.choose([views[1], views[0]], 0, 2, lambda j: True)

    def test_no_future_cherry_picking(self):
        views = [
            SimpleNamespace(observation=make(t, box))
            for t, box in ((0, A), (2, B), (3, C), (4, B))
        ]
        self.assertEqual(review.choose(views, 0, 2, lambda j: j != 1), (2, "shifted"))
        self.assertEqual(review.match(make(1), make(3)), "stationary")
        self.assertEqual(review.match(make(1), make(3, None, 0.1)), "no_repeat")

    def test_real_view_comparison(self):
        rng = np.random.default_rng(77)
        a = rng.integers(0, 256, (360, 640, 3), np.uint8)
        b = a.copy()
        b[10:40, 15:35] = 0
        first = review.fixed.camera_view(make(0), a)
        for image, cam, expected in [
            (a, "v", False),
            (b, "v", True),
            (b, "x", False),
            (np.roll(b, 130, axis=1), "v", False),
        ]:
            second = review.fixed.camera_view(make(2, B, camera=cam), image)
            self.assertEqual(
                bool(review.fixed.comparable_views(second, [first])), expected
            )
        self.assertTrue(review.weak_signal(first, a, []))
        self.assertFalse(
            review.weak_signal(review.fixed.camera_view(make(2, B, 0.5), b), b, [first])
        )

    def test_different_clips_and_distinct_successors(self):
        second = {"2": dict(status="supported", row=2)}
        rows = [
            dict(seconds=t, weak=True, alarm=False, next=second) for t in [0, 1]
        ] + [dict(seconds=3, weak=False, alarm=True)]
        clips = [dict(samples=rows), dict(samples=rows)]
        x = review.totals(clips, 2)
        self.assertEqual(
            (x["requests"], x["request_periods"], x["distinct_reads"]), (4, 2, 2)
        )
        self.assertEqual(
            (x["supported_periods"], x["weak_before"], x["supported_before"]), (2, 2, 0)
        )
        self.assertEqual(review.periods([0, 5, 10.01]), 2)

    def test_alarm_never_delayed_or_erased(self):
        first = {str(t): dict(status="no_next", row=None) for t in review.WAITS}
        clips = [
            dict(
                samples=[
                    dict(seconds=0, weak=False, alarm=True),
                    dict(seconds=0.5, weak=True, alarm=False, next=first),
                ]
            )
        ]
        for wait in review.WAITS:
            x = review.totals(clips, wait)
            self.assertEqual(x["alerts"], 1)
            self.assertEqual(x["weak_before"], 0)
            self.assertEqual(x["reasons"], {"no_next": 1})
