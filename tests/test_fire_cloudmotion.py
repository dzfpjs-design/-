"""Synthetic history, geometry and non-veto contract checks."""

from importlib.util import find_spec
from unittest import TestCase, skipUnless

AVAILABLE = bool(find_spec("cv2") and find_spec("numpy"))
if AVAILABLE:
    import numpy as np
    from scripts.fire_cloudmotion import W, H, advice, previous, measure
    from scripts.fire_cloudmotion_anchor import past, suspect
    from scripts.fire_cloudmotion_replay import episodes


def item(t):
    return dict(group="one", stamp=t, digest=str(t), size=[900, 700])


@skipUnless(AVAILABLE, "OpenCV required")
class MotionTest(TestCase):
    def test_never_future_or_other_view(self):
        seq = [item(t) for t in (0, 420, 480, 660)]
        current = item(720)
        extra = [current, item(780), dict(item(430), group="x"), dict(item(665), size=[20, 30])]
        for refs in (previous, past):
            self.assertEqual(refs(seq, current), refs(seq + extra, current))
            self.assertEqual([], refs(extra, current))
            self.assertEqual([], refs([dict(x, digest="same") for x in seq], current))

    def test_low_detail_requests_second_view_without_alert_decision(self):
        a = np.zeros((H, W), np.uint8)
        for refs in ([], [a, a]):
            event = advice(measure(a, refs), [0.2, 0.1, 0.4, 0.5])
            self.assertTrue(event["second"])
            self.assertEqual(set(event), {"second", "reasons", "support"})

    def test_static_scene_does_not_trigger_from_width(self):
        a = np.random.default_rng(1).integers(0, 255, (H, W), np.uint8)
        f = measure(a, [a, a])
        self.assertFalse(advice(f, [0.1, 0.1, 0.9, 0.55])["second"])
        self.assertIsNone(suspect(a, a, a, a))
        self.assertTrue(advice(dict(f, cells=24, columns=5), [0.4, 0.1, 0.5, 0.7])["second"])
        with self.assertRaises(ValueError):
            advice(f, [0.4, 0.5, 0.3, 0.1])

    def test_narrow_new_change_requires_support_and_persistence(self):
        a = np.random.default_rng(11).integers(35, 90, (H, W), np.uint8)
        b = a.copy()
        b[120:125, 252:256] = 255
        c = b.copy()
        c[118:122, 250:255] = 220
        self.assertIsNone(suspect(c, a, a, a))
        self.assertIsNotNone(suspect(c, b, a, a))

    def test_episodes_preserve_unflagged_and_count_first_separately(self):
        rows = [dict(group="one", stamp=t, width=0.1, second=t == 310, reasons=[]) for t in (10, 310, 611)]
        self.assertEqual(
            [(x["frames"], x["first"], x["delay"]) for x in episodes(rows)],
            [(2, False, 300), (1, False, None)],
        )
