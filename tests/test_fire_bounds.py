"""Offline bounds regressions, no imagery or proprietary weights required."""

from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

ML = all(find_spec(x) is not None for x in ("torch", "cv2", "numpy", "PIL"))

if ML:
    import numpy as np
    import torch
    from scripts import fire_bounds_train as fit
    from scripts import fire_bounds_eval as pred
    from scripts import fire_bounds_model as net
    from scripts.fire_bounds_audit import early_coverage


@skipUnless(ML, "Requires the offline ML environment")
class BoundsTests(TestCase):
    def test_four_boundaries_and_finite_gradient_for_mixed_examples(self):
        with torch.random.fork_rng(devices=[]):
            x = net.batch(np.zeros((2, 112, 112, 12), np.uint8), "cpu")
            self.assertTrue(x.is_contiguous())
            model = net.Bounds()
            result = model(x)
            self.assertEqual(tuple(result[1].shape), (2, 4, 28))
            loss = net.losses(result, torch.tensor([[0.3, 0.35, 0.6, 0.75], [0, 0, 0, 0]]))
            loss.backward()
            self.assertTrue(
                all(x.grad is not None and torch.isfinite(x.grad).all() for x in model.parameters())
            )
            self.assertTrue(torch.isfinite(net.losses(result, torch.zeros(2, 4))))

    def test_decoding_perpendicular_axes_not_transposed(self):
        values = torch.full((1, 4, 28), -100.0)
        for i, p in enumerate((1, 3, 20, 26)):
            values[0, i, p] = 100
        torch.testing.assert_close(net.decode(values), torch.tensor([[1.5, 3.5, 20.5, 26.5]]) / 28)

    def test_exclude_neighbor_and_prohibit_using_test_for_fitting(self):
        def row(site, token):
            return dict(site=site, digest=token, event=token, group=token + "_" + site)

        train = [row("wc", "20180101")]
        valid = [row("mw", "20180102"), row("bl", "20180103"), row("mg", "20180104")]
        with patch.object(fit, "source", side_effect=[(None, train), (None, valid)]) as called:
            _, kept = fit.inputs(None)
            self.assertEqual([x["site"] for x in kept], ["bl", "mg"])
            self.assertEqual([c.args[1] for c in called.call_args_list], ["train", "valid"])
        bad = dict(valid[-1], group="20180101_mg")
        with patch.object(fit, "source", side_effect=[(None, train), (None, [valid[1], bad])]):
            with self.assertRaises(ValueError):
                fit.inputs(None)
        with self.assertRaises(ValueError):
            fit.collect(None, None, "timeline", [])

    def test_agreement_never_replaces_existing_alert(self):
        base = dict(key="k", group="camera", stamp=127)
        alarm = dict(base, alarm=True, review=True, dual=[0.1, 0.2, 0.3, 0.4])
        new = dict(base, state="ok", plain=[0.1, 0.3, 0.8, 0.7], guarded=None)
        prior = dict(base, local=None)
        out = pred.combine(new, alarm, prior)
        self.assertTrue(out["alarm"])
        self.assertTrue(out["review"])
        self.assertEqual(out["guarded"], alarm["dual"])
        self.assertEqual(out["plain"], alarm["dual"])
        with self.assertRaises(ValueError):
            pred.combine(new, dict(alarm, stamp=128), prior)

    def test_threshold_is_strict_and_uncertainty_checked(self):
        info = dict(
            key="a", stamp=10, group="a", state="ok", peaks=[dict(box=[0.45, 0.45, 0.55, 0.55], score=1.0)]
        )
        rule = dict(limit=1.0, relative=0.35)

        def method(score, spread):
            return pred.prediction(info, iter([[score, 0.4, 0.4, 0.6, 0.6, spread]]), rule)

        self.assertIsNone(method(0, 0.2)["plain"])
        self.assertIsNotNone(method(0.01, 0.36)["plain"])
        self.assertIsNone(method(0.01, 0.36)["guarded"])
        self.assertIsNotNone(method(0.01, 0.35)["guarded"])

    def test_checkpoint_round_trip_and_tampering(self):
        with TemporaryDirectory() as raw:
            path = Path(raw) / "check.pt"
            state = dict(x=torch.zeros(2))
            digest = fit.checkpoint(path, state)
            self.assertEqual(digest, fit.data.file_sha(path))
            torch.testing.assert_close(torch.load(path, weights_only=True)["x"], state["x"])
            path.write_bytes(b"changed")
            self.assertNotEqual(digest, fit.data.file_sha(path))

    def test_unknown_boxes_excluded_and_failed_registration_counted(self):
        row = dict(key="frame", candidates=[], plain=None, guarded=None)
        truth = dict(digest="frame", t=60, box=[0.2, 0.2, 0.3, 0.3], box_status="annotated")
        stats = early_coverage([row, row], [truth, dict(truth, box_status="missing_annotation")])
        self.assertEqual((stats["labeled"], stats["no_geometry"]), (1, 1))
