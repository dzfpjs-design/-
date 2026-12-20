"""Regression checks for offline scale selection, recovery and alarm preservation."""

import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import numpy as np
    from scripts import fire_plume_scale as scale
    from scripts import fire_plume_scale_fit as fit
    from scripts import fire_plume_scale_assess as assess
    from scripts.fire_plume_scale_trace import trace
except ModuleNotFoundError as exc:
    if exc.name not in {"cv2", "numpy", "scipy", "torch", "PIL"}:
        raise
    raise unittest.SkipTest("requires the local visual analysis environment") from exc


A = [0.1, 0.2, 0.2, 0.3]
B = [0.6, 0.2, 0.7, 0.3]


def candidates():
    picks = [
        dict(original=A, box=B, score=0.8, source=0.5 - i / 100, valid=True)
        for i in range(20)
    ]
    views = [[dict(box=box, score=0.7 - i / 100) for i in range(10)] for box in [A, B]]
    return picks, views


class ScaleInputs(unittest.TestCase):
    def test_restore_refuses_changed_native_content_even_with_matching_clock(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "record.jpg").write_bytes(b"not the original")
            with self.assertRaises(ValueError):
                scale.restore(
                    path,
                    ".jpg",
                    [dict(digest="record", watch="f" * 64)],
                    {0: []},
                    [],
                    None,
                    0,
                )

    def test_no_history_cannot_borrow_a_detection(self):
        part = dict(outputs=[[]], policy="a", start=0, watches=["t"])
        rows = [dict(watch="t")]
        self.assertEqual(scale.validate(part, rows, {0: []}, 0, "a"), [[]])
        part["outputs"] = [candidates()[1]]
        with self.assertRaises(ValueError):
            scale.validate(part, rows, {0: []}, 0, "a")
        boxes, x = fit.features([], [], None)
        self.assertFalse(boxes)
        self.assertEqual(x.shape, (0, 58))

    def test_recovery_checks_view_count_order_and_commit(self):
        rows = [dict(watch="w")]
        part = dict(outputs=[candidates()[1]], policy="pin", start=0, watches=["w"])
        refs = {0: [3, 2, 1]}
        scale.validate(part, rows, refs, 0, "pin")
        for change in (
            dict(start=96),
            dict(policy="other"),
            dict(watches=["q"]),
            dict(outputs=[]),
            dict(outputs=[[]]),
        ):
            with self.assertRaises(ValueError):
                scale.validate(dict(part, **change), rows, refs, 0, "pin")
        for field, value in (
            ("score", float("nan")),
            ("score", 0.99),
            ("box", [0.8, 0, 0.7, 0.5]),
        ):
            broken = copy.deepcopy(part)
            broken["outputs"][0][0][3][field] = value
            with self.assertRaises(ValueError):
                scale.validate(broken, rows, refs, 0, "pin")

    def test_completed_parts_resume_without_running_the_network(self):
        with TemporaryDirectory() as folder:
            out = Path(folder)
            rows = [dict(watch="w", digest="r", stamp=1, size=[1, 1], group="a")]
            native = (out, ".jpg", rows, [([], [], False)], [[]])
            args = [out] * 7
            with (
                patch.object(scale.data, "split", return_value=native),
                patch.object(scale, "restore", return_value=None),
            ):
                scale.extract(None, args, "near")
                part = out / "near" / "0.json"
                with patch.object(scale, "infer", side_effect=AssertionError):
                    scale.extract(None, args, "near")
                    part.write_bytes(b"{}")
                    with self.assertRaises(ValueError):
                        scale.extract(None, args, "near")


class ScaleChoices(unittest.TestCase):
    def test_old_view_is_corrected_before_budgeting_and_not_double_counted(self):
        old, views = candidates()
        with patch.object(
            fit.scale.data, "proposals", return_value=[A, B] * 20
        ) as adjust:
            boxes, x = fit.features(old, views, None)
            adjust.assert_called_once_with(old, None)
        self.assertEqual(boxes, [A, B] * 10 + [A] * 10 + [B] * 10)
        self.assertEqual(x.shape, (40, 58))
        self.assertTrue(np.isfinite(x).all())

    def test_variants_of_the_same_peak_do_not_corroborate_each_other(self):
        xyxy = np.array([A, A, A])
        source = np.array([0, 0, 1])
        sequence = np.array([0, 0, 0])
        logsize = np.log(xyxy[:, 2:] - xyxy[:, :2])
        x = fit.support(0, source, sequence, np.array([0.3, 0.3, 0.5]), xyxy, logsize)
        np.testing.assert_allclose(x[:2], 0)
        self.assertEqual(x[2, 1], 1)

    def choose(
        self,
        *,
        old=None,
        current=None,
        alarm=False,
        follow=False,
        good=True,
        state="ok",
        limit=0,
    ):
        row = dict(
            alarm=alarm,
            current=current,
            follow=follow,
            good=good,
            state=state,
            photo=dict(extra=old, ready=True),
        )
        models = {
            k: dict(model=dict(mean=[0], scale=[1], weights=[0, 1]), limit=limit)
            for k in assess.ARMS
        }
        return assess.choose(row, [A, B], np.array([[0.0], [1.0]]), models)

    def test_threshold_does_not_change_the_fixed_volume_arm(self):
        low = self.choose(old=A, limit=1)
        self.assertFalse(low["scale"]["extra"])
        self.assertEqual(low["scale_fixed"]["extra"], B)
        high = self.choose()
        self.assertEqual(high["support"]["total"], B)
        self.assertIsNone(high["support_fixed"]["extra"])

    def test_no_new_work_on_bad_frames_or_existing_alerts(self):
        for change in (
            dict(current=A),
            dict(follow=True),
            dict(alarm=True),
            dict(good=False),
            dict(state="unavailable"),
        ):
            for result in self.choose(**change).values():
                self.assertIsNone(result["extra"])
                self.assertEqual(result["total"], change.get("current"))

    def test_unavailable_frame_cannot_gain_a_prior_marker(self):
        row = dict(photo=dict(extra=A, ready=False))
        with self.assertRaises(ValueError):
            assess.choose(row, [], np.empty((0, 58)), {})


class UntruncatedGrid(unittest.TestCase):
    def test_a_lower_ranked_peak_is_not_a_retained_detection(self):
        data = np.zeros((5, 24, 24), dtype=np.float32)
        data[0, 3, 3] = 2
        data[0, 19, 19] = 1
        peak = scale.decoder._prediction(data, 3 * 24 + 3)
        target = scale.decoder._prediction(data, 19 * 24 + 19)
        item = trace(data, target["box"], [peak])
        self.assertEqual(item["first_peak"], 2)
        self.assertTrue(item["grid_hit"])
        self.assertFalse(item["retained"])
        with self.assertRaises(ValueError):
            trace(data, target["box"], [target])

    def test_flat_top_is_one_region_and_background_does_not_vote(self):
        data = np.zeros((5, 24, 24), dtype=np.float32)
        data[0, 3:5, 3:5] = 2
        data[0, 19, 19] = 1
        items = [
            scale.decoder._prediction(data, j) for j in scale.decoder._peaks(data[0])
        ]
        self.assertEqual(len(items), 2)
        info = trace(data, items[-1]["box"], items)
        self.assertEqual(info["first_peak"], 2)
        self.assertTrue(info["retained"])

    def test_cell_outside_all_peaks_is_only_a_grid_opportunity(self):
        data = np.zeros((5, 24, 24), dtype=np.float32)
        data[0, 2, 2] = 4
        peak = scale.decoder._prediction(data, 2 * 24 + 2)
        target = scale.decoder._prediction(data, 20 * 24 + 20)
        item = trace(data, target["box"], [peak])
        self.assertTrue(item["grid_hit"])
        self.assertIsNone(item["first_peak"])
        self.assertFalse(item["retained"])
