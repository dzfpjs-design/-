"""Same-exposure review cannot displace or manufacture a primary alarm."""
from fractions import Fraction
import unittest

from scripts import fire_quality_second as study

SMALL = [.2, .3, .3, .4]
LARGE = [.1, .1, .8, .8]
ELSEWHERE = [.6, .7, .7, .8]


def row(primary, box=SMALL, jpeg="same"):
    return dict(primary=primary, box=box, secondary=.2, secondary_box=None, jpeg=jpeg, bytes=20)


def review(low, high, batches):
    times = [Fraction(i, 4) for i in range(len(low))]
    return study.review(batches, times, low, high)


class SameExposure(unittest.TestCase):
    def test_peak_only_no_substitution_of_a_better_looking_neighbor(self):
        low = [row(.4), row(.45), row(.42)]
        high = [row(.55), row(.48), row(.7)]
        data = review(low, high, [([0, 1, 2], False)])
        self.assertEqual(data["cost"]["lookups"], 1)
        self.assertFalse(data["prompts"])
        low[1] = row(.49, None)
        self.assertEqual(review(low, high, [([0, 1, 2], False)])["cost"]["lookups"], 0)

    def test_alarm_and_discontinuity_exclude_entire_batch(self):
        low = [row(.49), row(.50), row(.45)]
        data = review(low, [row(.8)]*3, [([0, 1], False), ([2], True)])
        self.assertEqual(data["cost"]["lookups"], 0)
        self.assertEqual(data["standard"]["first_ms"], 250)
        self.assertEqual(data["standard"]["alarms"], 1)

    def test_boundary_and_bad_alignment_are_separate(self):
        low = [row(.399), row(.4), row(.4)]
        high = [row(.9), row(.5), row(.6, ELSEWHERE)]
        data = review(low, high, [([i], False) for i in range(3)])
        self.assertEqual((data["cost"]["lookups"], data["cost"]["crossed"]), (2, 2))
        self.assertEqual([x["frame"] for x in data["prompts"]], [1])
        self.assertIsNone(data["standard"]["first_ms"])
        self.assertEqual(data["cost"]["extra_bytes"], 40)

    def test_large_boxes_repeats_and_prior_alert_count_toward_burden(self):
        low = [row(.8)] + [row(.4, LARGE)]*3
        high = [row(.9, LARGE)]*3 + [row(.9, LARGE, "moved")]
        data = review(low, high, [([i], False) for i in range(4)])
        cost = data["cost"]
        self.assertEqual((cost["broad_candidates"], cost["after_alarm"]), (3, 3))
        self.assertEqual((cost["repeats"], cost["neighbor_overlaps"]), (1, 2))
        self.assertEqual(data["standard"]["first_ms"], 0)

    def test_repeated_phases_do_not_add_clips_and_lead_uses_batch_ends(self):
        low = [row(.49), row(.3), row(.35), row(.5), row(.1)]
        high = [row(.7)]*5
        data = review(low, high, [([0, 1, 2], False), ([3, 4], False)])
        gain = review(low[:3], high[:3], [([0, 1, 2], False)])
        result = study.summarize({"one": [dict(phase=0, **data)],
                                  "two": [dict(phase=i, **gain) for i in range(2)]})
        self.assertEqual(result["extra_clips"], ["two"])
        self.assertEqual(result["extra_runs"], {"two": 2})
        self.assertEqual(result["earlier_batch_end_range_ms"], [500, 500])
        self.assertEqual(result["distinct_candidate_frames"], 2)
        self.assertEqual(result["standard"]["alarm_runs"], 1)
