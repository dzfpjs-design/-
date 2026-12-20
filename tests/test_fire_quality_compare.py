"""Quality changes only after weak evidence, without retroactive recomputation."""
from fractions import Fraction
import unittest

from scripts import fire_quality_compare as study


def row(primary=.1, size=10):
    return dict(primary=primary, secondary=.01, box=[.12, .21, .18, .26], secondary_box=None, bytes=size)


def run(times, low, high, mode="adaptive_250ms", groups=None):
    ticks = list(map(Fraction, times))
    groups = groups or [[i] for i in range(len(times))]
    return study.replay(study.sections(groups, ticks), ticks, low, high, mode)


class QualityComparison(unittest.TestCase):
    def test_only_frames_strictly_between_arrival_and_expiry_gain_detail(self):
        # The initial weak image, the exact arrival tick and the exact end tick stay at 72.
        observed = run([0, .25, .5, 2, 3.25], [row(.2)]+[row()]*4, [row(.8, 20)]*5)
        self.assertEqual((observed["first_ms"], observed["high"], observed["bytes"]), (500, 2, 70))
        self.assertEqual((observed["weak"], observed["alarms"]), (1, 2))

    def test_cannot_request_until_end_of_weak_batch_and_lag(self):
        times = [0, .5, 1, 2.5, 2.75]
        groups = [[0, 1, 2], [3, 4]]
        delayed = run(times, [row(.25)]*5, [row(.5)]*5, "adaptive_1500ms", groups)
        self.assertEqual((delayed["first_ms"], delayed["high"]), (2750, 1))
        alarm = run(times, [row(.5)]+[row(.25)]*4, [row(.5)]*5, groups=groups)
        self.assertEqual((alarm["first_ms"], alarm["batch_end_ms"], alarm["high"]), (0, 1000, 0))

    def test_break_cuts_a_batch_and_discards_unconsumed_detail(self):
        groups = [[0], [1, 2, 3, 4]]
        times = [0, .25, 2.5, 3, 3.25]
        parts = list(study.sections(groups, times))
        self.assertEqual(parts, [([0], False), ([1], False), ([2, 3, 4], True)])
        gap = run(times, [row(.2)]*5, [row(.8)]*5, groups=groups)
        self.assertEqual((gap["requests"], gap["high"], gap["first_ms"]), (1, 0, None))

    def test_exact_cooldown_and_boost_boundaries_for_fractional_pts(self):
        times = [Fraction(i, 3) for i in range(38)]
        low = [row(.25)]*38
        high = [row(.4, 15)]*38
        detail = run(times, low, high)
        self.assertEqual((detail["requests"], detail["high"]), (2, 10))
        self.assertEqual(detail["bytes"], 430)

    def test_phase_counts_and_distinct_clips_are_separate(self):
        pts = list(range(12))
        trials = study.trials(pts, Fraction(1, 8), [row(.5)]+[row()]*11,
                              [row(), row(.6)]+[row()]*10)
        self.assertEqual(len(trials), 10)
        self.assertEqual((trials[0]["phase"], trials[0]["head"]), (0, 0))
        self.assertEqual(trials[0]["standard"]["batch_end_ms"], 1000)
        summary = study.summarize({"pos": trials}, "high")
        self.assertEqual(summary["gained_runs"], {"pos": 5})
        self.assertEqual(summary["lost_runs"], {"pos": 5})
        self.assertEqual(summary["lost_phases"], [("pos", 0)])
        self.assertEqual(summary["gained_phases"], [("pos", 1)])
        self.assertFalse(summary["gained_clips"] or summary["lost_clips"])

    def test_reject_mismatched_exposure_and_source_identity(self):
        item = dict(frame=3, pts=5, jpeg="high")
        image = dict(index=3, pts=5, jpeg="high", paired="low")
        for field, value in (("pts", 6), ("index", 4), ("paired", "other"), ("jpeg", "low")):
            with self.assertRaises(ValueError):
                study.validate_frame(3, 5, item, {**image, field: value}, dict(jpeg="low"))
