"""Smoke onset evaluation invariants, without weights, archives or GPU."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

ML = all(find_spec(x) is not None for x in ("torch", "cv2", "numpy", "PIL"))
if ML:
    import numpy as np
    import torch
    from scripts import fire_rise as model, fire_rise_inputs as data, fire_rise_train as train
    from scripts import fire_rise_predict as predict, fire_rise_joint as joint, fire_rise_score as score


@skipUnless(ML, "Requires the offline ML environment")
class RiseTests(TestCase):
    def test_history_stays_in_camera_and_crosses_batch_cut(self):
        frames = [dict(stamp=i, site="a", group="d", size=[30, 20], digest=str(i))
                  for i in (1, 120, 270, 390, 450, 510)]
        batch, start = list(predict.split(frames, n=4))[1]
        self.assertEqual(start, 3)
        self.assertEqual([batch[k]["stamp"] for k in data.history(batch, start)], [390, 270, 120])
        for change in (dict(site="b"), dict(group="e"), dict(size=[10, 20]),
                       dict(digest="450"), dict(stamp=451)):
            replaced = [*batch]
            replaced[2] = dict(batch[2], **change)
            self.assertEqual(data.history(replaced, start), [])

    def test_original_and_inference_packet_integrity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "batch.json"
            predict.seal(path, "plan", [{"value": 1}])
            self.assertEqual(predict.read_packet(path, "plan"), [{"value": 1}])
            with self.assertRaises(ValueError):
                predict.read_packet(path, "other")
            with self.assertRaisesRegex(ValueError, "frame changed"):
                data.decode(root, dict(file=path.name, digest="invalid"))
            with self.assertRaisesRegex(ValueError, "outside"):
                data.decode(root, dict(file="../outside.jpg"))
            path.write_bytes(path.read_bytes().replace(b"value", b"other"))
            with self.assertRaises(ValueError):
                predict.read_packet(path, "plan")

    def test_negative_must_precede_first_view_and_calibration_clears_controls(self):
        box = [.4, .3, .5, .4]
        rows = [dict(event="fire", stamp=stamp, t=t, digest=str(stamp), box=label)
                for stamp, t, label in ((100, -400, None), (101, -399, None),
                                        (400, 0, box), (500, 0, None), (600, -1, box))]
        self.assertEqual(train.eligible(rows), {"100", "400"})
        metrics = train.calibrate([(rows[0], None), (rows[2], None)],
                                  [[dict(score=i, box=box)] for i in (.35, .4)])
        self.assertGreater(metrics["cutoff"], .35)
        self.assertEqual(metrics["early"], 1)

    def test_loss_finite_and_peak_suppression(self):
        out = torch.zeros(2, 5, 12, 12, requires_grad=True)
        model.objective(out, torch.tensor([[2., 1., 3., 3.], [0., 0., 0., 0.]])).backward()
        self.assertTrue(torch.isfinite(out.grad).all())
        peaks = out.detach().clone()
        peaks[0, 0, 4, 4:6] = torch.tensor([5., 4.])
        peaks[0, 0, 11, 11] = 3.
        self.assertEqual([x["score"] for x in model.candidates(peaks, limit=2)[0]], [5., 3.])

    def test_change_transfer_ignores_terrain_and_preserves_controls(self):
        background = np.full((model.SIDE, model.SIDE, 8), 128, np.uint8)
        plume = background.copy()
        plume[:, :, :3] = 0
        box = (70, 70, 110, 110)
        np.testing.assert_array_equal(model.transplant(background, plume, box, .8), background)
        plume[:, :, 3:] = 155
        result = model.transplant(background, plume, box, .8)
        self.assertGreater(result[90, 90, 3], 128)
        self.assertTrue((result[:60] == 128).all() and (background == 128).all())

    def test_joint_adds_only_matching_compact_pairs_and_never_replaces(self):
        a, b = [.3, .3, .4, .4], [.31, .31, .40, .39]
        other = [.7, .6, .8, .7]
        frame = dict(stamp=1, group="d", key="f", rise=a)
        branch = dict(frame, plain=b, guarded=b)
        self.assertEqual(joint.methods(frame, branch, None)["joint"], b)
        self.assertEqual(joint.methods(frame, branch, other)["joint"], other)
        for box in (None, other, [0., 0., .7, .9], [-.1, 0, .2, .3]):
            self.assertIsNone(joint.agree(a, box))
        for field in ("stamp", "group", "key"):
            with self.assertRaises(ValueError):
                joint.methods(frame, dict(branch, **{field: "wrong"}), None)

    def test_event_time_boundaries_and_prior_prompts(self):
        rows = [dict(event=event, seconds=t, kind="pre_onset" if t < -1 else "other", hint=True)
                for event, t in [("a", -1), ("a", 60), ("a", 61), ("b", 300),
                                 ("c", 301), ("d", -2), ("d", 0)]]
        stats = score.timed(rows, "hint")
        self.assertEqual([stats[k] for k in ("dates", "first_minute", "first_five",
                                             "no_prior_early", "prior_frames")], [4, 2, 3, 1, 1])
