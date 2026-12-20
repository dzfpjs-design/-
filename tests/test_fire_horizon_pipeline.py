"""Causal follow-up, calibration, lock and work-queue tests. Only synthetic frames."""

from datetime import datetime, timezone
from hashlib import sha256
import unittest

try:
    import numpy as np
    from scripts import fire_horizon_follow as follow, fire_horizon_compare as compare
    from scripts import fire_horizon_train as train
    from scripts import fire_horizon_review as review
except ModuleNotFoundError as exc:
    if exc.name not in {
        "torch",
        "safetensors",
        "onnxruntime",
        "cv2",
        "numpy",
        "PIL",
        "scipy",
        "av",
    }:
        raise
    raise unittest.SkipTest("requires offline vision packages") from exc

A = [0.1, 0.2, 0.3, 0.4]
B = [0.13, 0.22, 0.32, 0.41]
C = [0.6, 0.4, 0.8, 0.55]


class Decisions(unittest.TestCase):
    def test_calibrate_both_and_no_bonus_for_unknown_onset(self):
        rows = [
            dict(box=None, supplement=False),
            dict(box=None, supplement=True),
            dict(box=A, early=False),
            dict(box=B, early=True),
        ]
        outputs = [
            dict(score=x, box=b) for x, b in ((0.3, A), (0.7, A), (0.8, A), (0.7, B))
        ]
        score = train.calibration(rows, outputs)
        self.assertEqual(
            (score["limit"], score["prompt"], score["precise"], score["early"]),
            (0.7, 1, 1, 0),
        )
        self.assertAlmostEqual(score["utility"], 1.5)
        with self.assertRaises(ValueError):
            train.calibration(rows, outputs[:-1])
        with self.assertRaises(ValueError):
            train.calibration(
                rows, [dict(outputs[0], score=float("nan"))] + outputs[1:]
            )

    def test_pair_by_identity_and_capture(self):
        self.assertEqual(
            compare.net_changes({"a": 1, "b": 0}, {"b": 1, "a": 0}),
            dict(won=1, lost=1, retained=0),
        )
        with self.assertRaises(ValueError):
            compare.net_changes({"a": True}, {"b": True})

    def test_no_precision_claim_from_response_or_unknown(self):
        self.assertEqual(review.verdict(A, None), "有提示")
        self.assertEqual(review.verdict(A, []), "误报")
        self.assertEqual(review.verdict(A, [C]), "位置偏离")
        self.assertEqual(review.verdict(A, [B]), "位置吻合")

    def test_keep_existing_work_in_every_supplement(self):
        rows = [
            dict(group="view", key="a", stamp=0, base=True),
            dict(group="view", key="b", stamp=500, base=False),
        ]
        arms = {k: dict(strict=v) for k, v in zip(("a", "b"), (None, A))}
        result, added = compare.timeline(rows, arms)
        self.assertEqual(result["strict"]["frames"], 2)
        self.assertEqual(result["existing"]["frames"], 1)
        self.assertEqual(added, [dict(start=500, end=500, frames=1)])

    def test_heightened_cutoff_needs_independent_localization(self):
        raw = dict(raccoon=[[0.9, A]], quokka=[[0.8, B]])
        q = dict(logit=0.2, box=A)
        self.assertIsNotNone(compare.decide(q, raw, 0.19)["strict"])
        self.assertIsNone(compare.decide(q, raw, 0.2)["strict"])
        self.assertIsNone(compare.decide(dict(q, box=C), raw, 0.19)["strict"])

    def test_loss_of_checkpoint_rejected(self):
        history = []
        for i in range(train.head.EPOCHS):
            history.append(
                dict(
                    task="x",
                    epoch=i + 1,
                    previous=train.digest(history),
                    validation=dict(utility=1),
                )
            )
        self.assertEqual(train.selection("x", history)["best"]["epoch"], 1)
        with self.assertRaises(ValueError):
            train.selection("x", history[:-1])
        history[3]["previous"] = "forged"
        with self.assertRaises(ValueError):
            train.selection("x", history)


class NextView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(44)
        cls.image = rng.integers(0, 256, size=(360, 640, 3), dtype=np.uint8)
        cls.fresh = cls.image.copy()
        cls.fresh[30:40, 100:110] = 0
        cls.panned = np.roll(cls.image, 65, axis=1)

    def make(self, stamp=1, box=A, **changes):
        return dict(
            dict(
                key=sha256(str(stamp).encode()).hexdigest(),
                stamp=stamp,
                view="V",
                current=False,
                strong=None,
                weak=box,
                localized=True,
            ),
            **changes,
        )

    def run_frames(self, rows, second=None):
        def read(r):
            frame = follow.SmokeFrame(
                "A",
                r["view"],
                "n",
                r["key"],
                datetime.fromtimestamp(r["stamp"], timezone.utc),
                0.0,
            )
            sample = (
                self.image
                if r["stamp"] == 1
                else self.fresh
                if second is None
                else second
            )
            return follow.fixed.camera_view(frame, sample)

        return follow.recheck(rows, read)

    def test_second_look_never_backdated(self):
        first, second = self.run_frames([self.make(), self.make(61, B)])
        self.assertTrue(first["requested"])
        self.assertIsNone(first["box"])
        self.assertEqual(
            (second["reason"], second["stamp"], second["box"]), ("repeat", 61, B)
        )
        self.assertEqual(second["earlier"], first["key"])

    def test_stale_duplicate_other_view_and_deadline(self):
        for stamp, cam, raster, why in (
            (2, "V", None, "not_comparable"),
            (61, "V", self.image, "not_comparable"),
            (61, "V", self.panned, "not_comparable"),
            (10, "X", None, "expired"),
            (62, "V", None, "expired"),
        ):
            with self.subTest(stamp=stamp, cam=cam, reason=why):
                first, second = self.run_frames(
                    [self.make(), self.make(stamp, B, view=cam)], raster
                )
                self.assertIsNone(second["box"])
                self.assertEqual(second["disposition"], why)
        with self.assertRaises(ValueError):
            self.run_frames([self.make(), self.make()])

    def test_stationary_or_distant_does_not_confirm(self):
        for box in [A, C]:
            row = self.run_frames([self.make(), self.make(20, box)])[1]
            self.assertIsNone(row["box"])
            self.assertEqual(row["disposition"], "outside_motion_range")

    def test_missing_localizer_and_end_of_sequence(self):
        rows = self.run_frames(
            [self.make(localized=False), self.make(20, B, localized=False)]
        )
        self.assertEqual(rows[1]["disposition"], "no_localization")
        self.assertEqual(follow.summarize(rows)["without_next"], 1)

    def test_existing_or_strong_never_waits_for_recheck(self):
        rows = self.run_frames([self.make(current=True), self.make(20, B, strong=B)])
        self.assertEqual(follow.summarize(rows)["requests"], 0)
        self.assertTrue(rows[0]["base"])
        self.assertEqual((rows[1]["reason"], rows[1]["box"]), ("direct", B))
