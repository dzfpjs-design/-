"""Do not infer lead time from video playback speed or uncertain timestamps."""

import unittest
from importlib.util import find_spec

from scripts.fire_episode_clock import ALPHABET, read_clock, timeline


def scores(token):
    import numpy as np

    return np.eye(len(ALPHABET))[[ALPHABET.index(c) for c in token]]


@unittest.skipUnless(find_spec("numpy"), "Needs array runtime")
class CameraTime(unittest.TestCase):
    def test_interval_across_midnight(self):
        items = timeline(
            "fixture",
            [scores(t) for t in ("20241231.235959", "20250101.000101")],
            [dict(i=0, watch="x"), dict(i=1, watch="y")],
        )
        self.assertEqual([r["seconds"] for r in items], [0, 62])
        self.assertEqual(items[1]["jpeg"], "y")

    def test_low_confidence_and_invalid_dates(self):
        for missing, other in [(0.84, 0.1), (1, 0.86), (float("nan"), 0.1)]:
            matrix = scores("20240711.180010")
            matrix[0, 2], matrix[0, 3] = missing, other
            with self.assertRaises(ValueError):
                read_clock(matrix)
        for bad in ("20240231.180010", "20240711.240010", "202407110180010"):
            with self.assertRaises(ValueError):
                read_clock(scores(bad))

    def test_reversed_repeated_incomplete_or_disagreeing(self):
        first = scores("20240711.180010")
        earlier = scores("20240711.180009")
        for pair in ([first, first], [first, earlier], [first], [earlier, first]):
            with self.assertRaises(ValueError):
                timeline("fog05", pair, [dict(i=0, watch="x"), dict(i=1, watch="y")])
