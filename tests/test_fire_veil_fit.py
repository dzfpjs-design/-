"""Development split, review workload and score controls without real camera data."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import numpy as np
    from scripts import fire_veil_assess as assess
    from scripts import fire_veil_fit as fit
    from scripts.fire_veil_extent import alternatives
    from scripts.fire_veil_data import load_part, store, notify, checked
except ModuleNotFoundError as exc:
    if exc.name not in {"cv2", "numpy", "scipy", "torch", "PIL"}:
        raise
    raise unittest.SkipTest("requires the local visual analysis environment") from exc

FIRST = [0.2, 0.2, 0.3, 0.3]
SECOND = [0.5, 0.5, 0.65, 0.65]


def row(**changed):
    defaults = dict(
        good=True,
        current=None,
        alarm=False,
        follow=False,
        photo=dict(extra=None, ready=True),
    )
    return {**defaults, **changed}


def models(limit=0):
    return {
        k: dict(
            limit=limit,
            model=dict(
                mean=[0.0] * w, scale=[1.0] * w, weights=[0.0, 1.0] + [0.0] * (w - 1)
            ),
        )
        for k, w in fit.WIDTHS.items()
    }


class Trial(unittest.TestCase):
    def setUp(self):
        self.x = np.zeros((2, 71))
        self.x[0, 0] = 1.0
        self.x[1, 0] = 2.0
        self.boxes = [FIRST, SECOND]

    def test_fixed_frame_budget_does_not_change_eligibility(self):
        chosen = assess.choose(row(), self.boxes, self.x, models())
        for arm in assess.ARMS:
            self.assertIsNone(chosen[arm + "_fixed"]["total"])
            self.assertEqual(chosen[arm]["extra"], SECOND)
        original = row(photo=dict(extra=FIRST, ready=True))
        equal = assess.choose(original, self.boxes, self.x, models(2))
        for arm in assess.ARMS:
            self.assertEqual(equal[arm + "_fixed"]["extra"], SECOND)
            self.assertIsNone(equal[arm]["extra"])
        too_large = assess.choose(
            original, [FIRST, [0.0, 0.0, 1.0, 1.0]], self.x, models()
        )
        self.assertTrue(
            all(too_large[a + "_fixed"]["extra"] == FIRST for a in assess.ARMS)
        )

    def test_existing_cue_or_unusable_source_is_protected(self):
        for arg in (
            dict(alarm=True),
            dict(follow=True),
            dict(current=FIRST),
            dict(state="alignment"),
            dict(good=False),
        ):
            outputs = assess.choose(row(**arg), self.boxes, self.x, models())
            self.assertTrue(
                all(
                    not r["extra"] and r["total"] == arg.get("current")
                    for r in outputs.values()
                )
            )
        with self.assertRaises(ValueError):
            assess.choose(row(), [], self.x, models())

    def test_no_label_or_onset_can_change_output(self):
        before = assess.choose(row(boxes=[SECOND], lag=0), self.boxes, self.x, models())
        self.assertEqual(
            before, assess.choose(row(boxes=[], lag=-500), self.boxes, self.x, models())
        )

    def training(self):
        labels = []
        inputs = []
        for event, dates in (("alpha", [-300, -299, 0, 60, 70]), ("beta", [0, 10])):
            for t in dates:
                label = dict(
                    split="train",
                    group=event,
                    event=event,
                    t=t,
                    stamp=1000 + t,
                    digest=f"{event}-{t}",
                    box=SECOND if t >= 0 else None,
                )
                labels.append(label)
                inputs.append(
                    (label, self.boxes, self.x if t >= 0 else np.zeros_like(self.x))
                )
        return inputs, labels

    def test_other_proposals_are_comparisons_not_negative_images(self):
        batch, counts = fit.samples(*self.training())
        x, y, w, pairs, pw = batch
        self.assertEqual(counts, [[2, 3], [1, 2], [1, 1]])
        self.assertEqual(len(x), 7)
        self.assertEqual(len(pairs), 5)
        self.assertAlmostEqual(w[y == 0].sum(), 0.5)
        self.assertAlmostEqual(pw.sum(), 0.5)
        np.testing.assert_allclose(w[:3], [0.125, 0.0625, 0.0625])
        self.assertTrue((x[y == 0] == 0).all())
        for arm, width in fit.WIDTHS.items():
            model = fit.solve(*batch, width)
            self.assertEqual(len(model["mean"]), width)
            self.assertGreater(model["weights"][1], 0, arm)

    def test_no_calibration_frames_in_fit_and_no_reordering(self):
        items, labels = self.training()
        labels[1]["split"] = "valid"
        with self.assertRaises(ValueError):
            fit.samples(items, labels)
        items, labels = self.training()
        with self.assertRaises(ValueError):
            fit.samples(items, labels[::-1])

    def test_resume_verifies_shape_and_integrity_before_use(self):
        with TemporaryDirectory() as d:
            block = Path(d) / "0.f32"
            mark = block.with_suffix(".done")
            arr = np.ones((1, 40, 52), dtype="<f4")
            pin = store(block, arr.tobytes())
            notify(mark, pin)
            np.testing.assert_array_equal(load_part(block, mark.read_text(), 1), arr)
            with self.assertRaises(ValueError):
                load_part(block, pin, 2)
            block.write_bytes(arr.tobytes()[:-1] + b"x")
            with self.assertRaises(ValueError):
                load_part(block, pin, 1)
            with self.assertRaises(ValueError):
                checked(mark, "a" * 64)


class ReviewExtent(unittest.TestCase):
    def test_border_clipping_does_not_move_hints_to_unrelated_peaks(self):
        edge = [0.9, 0.4, 1.0, 0.55]
        other = [0.2, 0.3, 0.3, 0.4]
        adjacent = [0.82, 0.4, 0.98, 0.55]
        boxes = [edge, other, adjacent]
        result = alternatives(boxes, boxes, [2.0, 1.5, 1.0])
        self.assertEqual(result["interior"], adjacent)
        self.assertEqual(result["native"], edge)
        for low in (0.0, -1.0, 0.000001):
            self.assertEqual(
                alternatives(boxes, boxes, [2.0, 1.5, low])["interior"], edge
            )

    def test_native_position_cannot_expand_to_an_unrelated_or_oversized_region(self):
        options = [SECOND, FIRST]
        for invalid in (FIRST, [0.0, 0.0, 1.0, 1.0]):
            chosen = alternatives(options, [invalid, FIRST], [3.0, 1.0])
            self.assertTrue(all(x == SECOND for x in chosen.values()))
        with self.assertRaises(ValueError):
            alternatives(options, options, [float("nan"), 0.0])
        with self.assertRaises(ValueError):
            alternatives(options, options, [0.0, 0.0])
