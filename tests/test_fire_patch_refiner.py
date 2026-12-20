"""Synthetic smoke geometry, paired negative, recovery and publication guard tests."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

try:
    import numpy as np
    import torch
    from scripts import fire_patch_model as net, fire_patch_train as train
    from scripts import fire_patch_runtime as runtime, fire_patch_infer as infer, fire_patch_assess as assess
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL", "torch", "safetensors", "onnx", "onnxruntime", "scipy"):
        raise
    raise unittest.SkipTest("requires local smoke model dependencies") from exc

small = [.5, .2, .503, .207]
remote = [.4, .3, .5, .4]


class PatchInputs(unittest.TestCase):
    def test_single_head_remains_eligible(self):
        out = net.data.candidates(dict(raccoon=[[.001, small]], quokka=[]))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["box"], small)
        self.assertEqual(out[0]["aux"][2], 0)
        with self.assertRaises(ValueError):
            net.data.candidates(dict(raccoon=[[.3, [.4, .1, .2, .9]]], quokka=[]))

    def test_border_is_replicated_not_wrapped(self):
        image = np.zeros((198, 512, 3), np.uint8)
        image[:, :20, 0] = 255
        image[:, -20:, 2] = 255
        view = net.data.crop(image, [0., .2, .008, .24])
        self.assertEqual(view.shape, (128, 128, 3))
        self.assertEqual(view[:, :, 0].min(), 255)
        self.assertEqual(view[:, :, 2].max(), 0)

    def test_copy_scores_only_to_same_training_view(self):
        a = dict(digest="a", group="same", site="p", event="q", t=0, stamp=800, box=small, supplement=False)
        b = dict(a, digest="b", t=-300, stamp=500, box=None)
        c = dict(b, digest="c", group="other")
        groups = dict(a=net.data.candidates(dict(raccoon=[[.25, small]], quokka=[])), b=[], c=[])
        self.assertEqual(net.data.add_background(groups, [a, b, c]), 1)
        self.assertFalse(groups["c"])
        item = groups["b"][0]
        self.assertTrue(item["control"])
        self.assertEqual(item["source"], ["a", 0])
        self.assertEqual(item["aux"], groups["a"][0]["aux"])
        with self.assertRaises(ValueError):
            net.data.add_background(groups, [a, dict(b, stamp=501), c])

    def test_synthetic_anchors_cannot_be_scored_as_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            raw = bytes(net.CHANNELS*2)
            (path/"0.bin").write_bytes(raw)
            a = train.freeze(path/"0.json", dict(keys=["a"], data=hashlib.sha256(raw).hexdigest(),
                                                  count=1, plan="x"))
            pin = train.freeze(path/"index.json", dict(blocks={"0": a}, count=1, plan="x"))
            records = {"a": [dict(control=True)]}
            with self.assertRaises(ValueError):
                train.load(path, "replay", records, "x", pin, "cpu")
            (path/"0.bin").write_bytes(raw[:-1])
            with self.assertRaises(ValueError):
                train.load(path, "train", records, "x", pin, "cpu")


class Refinement(unittest.TestCase):
    def test_subcell_identity_and_clipped_box_stay_valid(self):
        a = torch.tensor([small, [0., 0., .005, .005]])
        b = net.correct(a, torch.zeros_like(a))
        torch.testing.assert_close(b, a, rtol=0, atol=1e-7)
        moved = net.correct(a, torch.full_like(a, -10.))
        self.assertTrue((moved[:, 2:] > moved[:, :2]).all())
        self.assertTrue((moved >= 0).all())
        self.assertTrue((moved <= 1).all())
        torch.testing.assert_close(net.overlap(a, a), torch.ones(2))

    def test_geometric_loss_has_gradient_when_off_target(self):
        x = torch.tensor([small], requires_grad=True)
        (1-net.overlap(x, torch.tensor([remote]))).sum().backward()
        self.assertTrue(torch.isfinite(x.grad).all())
        self.assertGreater(float(x.grad.abs().sum()), 0.)

    def test_tied_background_never_passes_strict_cut(self):
        rows = [dict(digest=str(i), box=None) for i in range(157)] + [dict(digest="y", box=small)]
        best = {str(i): dict(box=small, score=max(1, i//2)) for i in range(154)}
        best["y"] = dict(box=small, score=100)
        cuts = net.calibrate(rows, best)["cuts"]
        self.assertEqual(cuts["strict"]["negative"], 0)
        self.assertLessEqual(cuts["review"]["negative"], 3)
        self.assertEqual(cuts["review"]["accurate"], 1)
        f = dict(rows={"a": best["153"], "b": None, "y": best["y"]}, cuts=cuts)
        self.assertEqual(infer.select(f, "strict", "box"), dict(a=None, b=None, y=small))

    def test_two_different_positions_never_imply_consensus(self):
        self.assertIsNone(runtime.agree(dict(contrast=small, visual=remote, scores=small))["pair"])
        self.assertIsNone(runtime.agree(dict(contrast=small, visual=small, scores=remote))["triple"])
        self.assertEqual(runtime.agree(dict.fromkeys(net.MODES, small))["triple"], small)
        self.assertEqual(runtime.agree(dict.fromkeys(net.MODES)), dict.fromkeys(("original", "pair", "triple")))
        with self.assertRaises(ValueError):
            runtime.agree(dict(contrast=small, scores=small))

    def test_primary_box_not_silently_replaced(self):
        row = dict(key="k", seconds=0, boxes=[small], selected=dict(current=remote))
        clips = [dict(frames=[row], outside=True)]
        values = assess.windows(clips, {"k": small})
        self.assertEqual(values["small"]["accurate"], 0)
        row["selected"]["current"] = None
        self.assertEqual(assess.windows(clips, {"k": small})["outside"]["first_correct"], 1)

    def test_invalid_bundle_or_attempt_to_deploy_fails_before_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            record = dict(sources=runtime.sources(), encoder=net.data.region.features.source.PIN,
                          detector=runtime.net.MODELS, deploy=True, field_evidence=False, acceptance=False)
            blob = json.dumps(record).encode()
            (root/"bundle.json").write_bytes(blob)
            for token in ("0"*64, hashlib.sha256(blob).hexdigest()):
                with self.assertRaises(ValueError):
                    runtime.Detector(root, token, root, root)
