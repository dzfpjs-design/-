"""Synthetic tests for single-view smoke research; never read a field or sealed image."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import numpy as np
    import torch
    from scripts import fire_still_assess as assess
    from scripts import fire_still_cost as cost
    from scripts import fire_still_export as portable
    from scripts import fire_still_head as head
    from scripts import fire_still_replay as replay
    from scripts import fire_still_triple as triple
    from scripts.fire_blind_infer import freeze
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
    raise unittest.SkipTest("requires offline smoke research environment") from exc

A = [0.2, 0.25, 0.3, 0.35]
B = [0.55, 0.25, 0.65, 0.35]


class Pipeline(unittest.TestCase):
    def test_same_day_other_view_and_five_minute_edge(self):
        day = [
            dict(event="a", stamp=1200, t=0),
            dict(event="a", stamp=1600, t=100),
            dict(event="b", stamp=1700, t=0),
        ]
        rows = [
            dict(event=e, stamp=s, box=box)
            for e, s, box in [
                ("a", 900, None),
                ("a", 901, None),
                ("a", 1600, B),
                ("b", 1300, None),
            ]
        ]
        self.assertEqual(head.eligible(rows, day), [0, 2, 3])
        with self.assertRaises(KeyError):
            head.eligible(rows, day[:2])

    def test_feature_weights_and_peak_shapes(self):
        with self.assertRaises(ValueError):
            replay.features.Backbone(b"wrong encoder")
        model = head.Locator().eval()
        with torch.inference_mode():
            y = model(torch.zeros(1, 256, 6, 8), torch.ones(1, 512, 3, 4))
        self.assertEqual(y.shape, (1, 5, 6, 8))
        self.assertTrue(torch.isfinite(y).all())

    def test_portable_peak_decoder_and_strict_threshold(self):
        y = torch.zeros(1, 5, head.HEIGHT, head.WIDTH)
        for x in (0, head.WIDTH // 2, head.WIDTH - 1):
            y.zero_()
            y[0, :, 32, x] = torch.tensor([2.5, 0.15, -0.15, -1.0, -0.3])
            original = head.boxmodel.peaks(y)[0]
            logit, box, prompt = portable.decode(y, 2.5)
            self.assertEqual(logit.item(), original["score"])
            np.testing.assert_allclose(box[0].tolist(), original["box"], atol=1e-6)
            self.assertFalse(prompt.item())

    def test_resume_requires_same_keys_and_digest(self):
        with TemporaryDirectory() as directory:
            out = Path(directory)
            pin = freeze(out / "batch", dict(plan="x", rows={"k": 3}))
            freeze(out / "batch.sha256", pin)
            self.assertEqual(replay.verify(out, "x", ["k"], "batch")[0], {"k": 3})
            for run, key in (("y", "k"), ("x", "m")):
                with self.assertRaises(ValueError):
                    replay.verify(out, run, [key], "batch")
            (out / "batch").write_bytes(b'{"plan":"x","rows":{"k":4}}')
            with self.assertRaises(ValueError):
                replay.verify(out, "x", ["k"], "batch")
            with self.assertRaises(ValueError):
                head.snapshot_path(out, "../weights")

    def test_optimizer_state_round_trip(self):
        net = torch.nn.Linear(2, 1)
        opt = torch.optim.AdamW(net.parameters())

        def step(model, optimizer):
            optimizer.zero_grad()
            loss = model(torch.ones(1, 2)).square().sum()
            loss.backward()
            optimizer.step()

        step(net, opt)
        cloned = torch.nn.Linear(2, 1)
        second = torch.optim.AdamW(cloned.parameters())
        head.restore(cloned, head.weights(net, opt), second)
        step(net, opt)
        step(cloned, second)
        for x, y in zip(net.parameters(), cloned.parameters(), strict=True):
            self.assertTrue(torch.equal(x, y))

    def test_high_detection_not_automatically_strict(self):
        duo = dict(base81=[0.9, A], agreement=[0.9, A])
        one = dict(prompt=True, box=B)
        guesses = assess.decide(one, duo, None)
        self.assertEqual(guesses["confirmed"], A)
        self.assertIsNone(guesses["strict"])
        with self.assertRaises(ValueError):
            assess.decide(one, duo, A)
        self.assertEqual(assess.decide(dict(one, box=A), duo, A)["strict"], A)

    def test_union_does_not_match_a_box_on_a_different_exposure(self):
        rows = []
        for label, guess in ((A, B), (B, A)):
            v = dict(
                old=assess.matches(guess, [label]), new=assess.matches(None, [label])
            )
            rows.append(dict(hits={"any": assess.union(v, ["old", "new"])}))
        result = assess.summarize([rows], ("any",))
        self.assertEqual(result["arms"]["any"], dict(response=1, covered=0, iou50=0))

    def test_periods_count_distinct_supplemental_work(self):
        rows = [
            dict(group=g, stamp=t, base=b, proposals={"candidate": None if b else A})
            for g, t, b in [
                ("a", 100, True),
                ("a", 400, False),
                ("a", 701, False),
                ("b", 701, False),
            ]
        ]
        self.assertEqual(
            cost.demand(rows, "candidate"),
            dict(frames=4, added=3, periods=3, new_periods=2),
        )

    def test_scoring_uses_the_same_inputs(self):
        self.assertTrue(all(assess.PINS[k] == v for k, v in triple.PINS.items()))
        self.assertEqual(triple.DAYS, cost.DAYS)
        self.assertEqual(triple.PAIR, assess.PAIR)
