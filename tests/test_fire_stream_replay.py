"""Causal timing, interrupted inference and clean-start accounting."""

import unittest
from unittest.mock import Mock

try:
    from scripts import fire_stream_assess as report, fire_stream_demand as demand
except ModuleNotFoundError as exc:
    if exc.name not in ("numpy", "torch", "cv2", "onnxruntime", "PIL", "safetensors", "scipy"):
        raise
    raise unittest.SkipTest("requires local smoke model dependencies") from exc

A = [.21, .32, .25, .4]
B = [.70, .31, .74, .4]


def seen(visited, rows):
    return dict(visited=visited, alarms=[], extra=0,
                cues={str(i): [None, b, b, b, b, b] for i, b in rows.items()})


class Scoring(unittest.TestCase):
    frames = {"order": list("abc")}
    truth = [(-10, []), (0, [A]), (37, [A])]

    def test_wrong_then_right_and_prior(self):
        values = report.marked_summary(self.frames, seen([0, 1, 2], {0: A, 1: B, 2: A}), self.truth, 1)
        self.assertEqual(values["hit"], 1)
        self.assertEqual(values["first"], 37)
        self.assertEqual(values["before_mark"], 1)
        self.assertEqual(values["clean"], 0)
        self.assertEqual(values["off_first"], 1)
        self.assertEqual(values["accurate_first"], 0)

    def test_zero_offset_is_a_hit(self):
        values = report.marked_summary(self.frames, seen([1], {1: A}), self.truth, 1)
        self.assertEqual((values["first"], values["clean"], values["initial"]), (0, 1, 1))

    def test_no_opportunity_is_separate_and_stays_in_denominator(self):
        values = [report.marked_summary(self.frames, seen(sample, {}), self.truth, 1)
                  for sample in ([], [0], [0, 1])]
        stats = report.summarize([values], 1)["total"]
        self.assertEqual((stats["no_frame"], stats["missed"], stats["hit"]), (2, 1, 0))

    def test_rejects_unseen_or_reordered_frame_and_dropped_primary(self):
        for packet in (seen([0], {1: A}), seen([1, 0], {}), seen([1, 1], {}),
                       dict(seen([0], {}), alarms=[0]), dict(seen([1], {}), cues={"1": [A]*5+[B]})):
            with self.assertRaises(ValueError):
                report.unpack(self.frames, packet)

    def test_bad_frame_cache_rejected_including_when_argmax_does_not_change(self):
        source = report.replay.source
        outputs = dict.fromkeys(report.policy.HEADS)
        row = dict(plan="test", key="frame", outputs=outputs, binding=source.digest(outputs))
        self.assertEqual(source.unpack(row, "test", "frame"), outputs)
        row["outputs"]["prior"] = {"prompt": False}
        with self.assertRaises(ValueError):
            source.unpack(row, "test", "frame")


class ExtraEvidence(unittest.TestCase):
    def setUp(self):
        self.local = Mock()
        self.decision = dict(alarm=False, follow_up=False, follow_up_box=None, smoke_probability=.21,
                             box=A, secondary_score=.1, secondary_box=B, observation_issue="single_frame")

    def run_check(self, **kwargs):
        return demand.on_demand({**self.decision, **kwargs}, b"frame", self.local)

    def test_no_supplement_on_existing_alert_or_review(self):
        for alarm in (True, False):
            self.assertEqual(self.run_check(alarm=alarm, follow_up=True, follow_up_box=A), ("base", A))
        self.local.predict.assert_not_called()

    def test_bad_signal_or_no_hint_skips_extra_compute(self):
        for issue in ("low_detail", "stale", "frozen", "auxiliary_unavailable"):
            self.assertEqual(self.run_check(observation_issue=issue), ("skip", None))
        self.assertEqual(self.run_check(smoke_probability=.19), ("skip", None))
        self.local.predict.assert_not_called()

    def test_failure_and_malformed_output_can_recover_without_changing_decision(self):
        def proposal(box):
            return dict(prior=None, contrast=dict(score=2., before=box, prompt=True), contrast_extra=None)

        self.local.predict.side_effect = [RuntimeError("offline"), proposal([]), proposal(B), proposal(A)]
        self.assertEqual(self.run_check(), ("unavailable", None))
        self.assertEqual(self.run_check(), ("unavailable", None))
        self.assertEqual(self.run_check(), ("called", None))
        self.assertEqual(self.run_check(), ("called", A))
        self.assertFalse(self.decision["alarm"])
        self.assertIsNone(self.decision["follow_up_box"])
