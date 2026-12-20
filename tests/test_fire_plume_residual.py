"""Bounded smoke-box corrections cannot create or replace an operational cue."""

from copy import deepcopy
import math
import unittest
from unittest.mock import patch

try:
    import numpy as np
    from scripts.fire_plume_residual import (
        adjust,
        apply,
        learn,
        estimate,
        revise,
        opportunity,
    )
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "PIL", "cv2"}:
        raise
    raise unittest.SkipTest("requires the local camera model runtime") from exc


BOX = [0.25, 0.25, 0.5, 0.375]
REVISED = [0.25, 0.25, 0.5625, 0.34375]


class ResidualGeometry(unittest.TestCase):
    def test_identity_and_shift_scaled_by_original_width_and_height(self):
        self.assertEqual(apply(BOX, [0] * 4), BOX)
        result = apply(BOX, [0.125, -0.125, math.log(1.25), math.log(0.75)])
        for actual, expected in zip(result, REVISED, strict=True):
            self.assertAlmostEqual(actual, expected)

    def test_out_of_frame_edges_are_clipped(self):
        box = [0, 0.875, 0.25, 1]
        self.assertEqual(apply(box, [-0.125, 0.125, 0, 0]), [0, 0.890625, 0.21875, 1])

    def test_exact_half_overlap_is_allowed_but_lower_overlap_is_not(self):
        self.assertEqual(
            apply(BOX, [0, 0, math.log(0.5), 0]), [0.3125, 0.25, 0.4375, 0.375]
        )
        self.assertEqual(apply(BOX, [0, 0, math.log(0.49), 0]), BOX)
        self.assertEqual(apply(BOX, [1, 0, 0, 0]), BOX)

    def test_area_limit_applies_even_with_high_overlap(self):
        box = [0, 0, 0.5, 0.25]
        # The proposed box has area 0.15 and contains the original.
        self.assertEqual(apply(box, [0, 0.1, 0, math.log(1.2)]), box)

    def test_nonfinite_offsets_or_log_scales_are_rejected(self):
        for value in (math.inf, -math.inf, math.nan):
            for axis in range(4):
                residual = [0] * 4
                residual[axis] = value
                with (
                    self.subTest(axis=axis, value=value),
                    self.assertRaises(ValueError),
                ):
                    apply(BOX, residual)


class FixedDisplay(unittest.TestCase):
    def test_only_an_existing_supplement_can_move(self):
        for current, extra, ready, proposed, expected in (
            (BOX, None, True, REVISED, None),
            (None, None, False, REVISED, None),
            (None, None, True, REVISED, None),
            (None, BOX, True, None, BOX),
            (None, BOX, True, REVISED, REVISED),
        ):
            with self.subTest(
                current=current, extra=extra, ready=ready, proposed=proposed
            ):
                row = dict(
                    current=current,
                    photo=dict(extra=extra, total=current or extra, ready=ready),
                )
                before = deepcopy(row)
                result = adjust(row, "photo", proposed)
                self.assertEqual(
                    result, dict(extra=expected, total=current or expected, ready=ready)
                )
                self.assertIsNot(result, row["photo"])
                self.assertEqual(row, before)

    def test_operational_and_supplementary_cues_cannot_coexist(self):
        row = dict(current=BOX, photo=dict(extra=BOX, total=BOX, ready=True))
        with self.assertRaises(ValueError):
            adjust(row, "photo", REVISED)


class ModelIsolation(unittest.TestCase):
    def setUp(self):
        self.pick = dict(original=BOX, box=BOX, source=0.5, score=0.9, valid=True)
        self.items = [[self.pick] for _ in range(4)]
        self.rows = [
            dict(
                split="train",
                event="a",
                stamp=100 + i,
                t=i,
                box=REVISED if i >= 0 else None,
                group="site",
            )
            for i in (-300, 0, 60, 120)
        ]

    def test_training_counts_are_per_stage_and_only_from_training(self):
        model = learn(self.rows, self.items)
        self.assertEqual(
            (model["events"], model["frames"], model["samples"]), ([1, 1], [1, 2], 6)
        )
        prediction = estimate(model, [self.pick])
        self.assertTrue(np.isfinite(prediction).all())
        self.assertGreater(prediction[0, 2], 0)
        self.assertLess(prediction[0, 3], 0)
        self.rows[0]["split"] = "valid"
        with self.assertRaises(ValueError):
            learn(self.rows, self.items)

    def test_proposal_coverage_is_separate_from_the_shown_frames(self):
        # A 25% shift along both axes is too far from the original reference.
        # A 10% correction along both axes brings it back within the match rule.
        target = [0.3125, 0.28125, 0.5625, 0.40625]
        rows = [
            dict(
                event="e",
                stamp=100 + i,
                lag=i,
                boxes=[target],
                current=None,
                photo=dict(extra=None, total=None, ready=True),
            )
            for i in (0, 60, 61)
        ]
        original = deepcopy(rows)
        with patch(
            "scripts.fire_plume_residual.estimate",
            return_value=np.array([[0.1, 0.1, 0, 0]] * 2),
        ):
            cases = opportunity(rows, self.items[:3], {})
        self.assertEqual(len(cases), 2)
        self.assertTrue(
            all(r["both"] and not r["size"] and not r["original"] for r in cases)
        )
        self.assertEqual(rows, original)

    def test_no_overwrite_or_motion_without_eligible_proposals(self):
        rows = [
            dict(
                group="a",
                stamp=10,
                current=BOX,
                photo=dict(extra=None, total=BOX, ready=False),
                context=dict(extra=None, total=BOX, ready=False),
            )
        ]
        revise(rows, [[]], {}, {})
        for name in ("photo_size", "photo_both", "context_size", "context_both"):
            self.assertEqual(rows[0][name], dict(extra=None, total=BOX, ready=False))
