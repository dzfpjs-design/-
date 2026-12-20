"""Controlled timing, gradient and geometry tests, without reading any field material."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import numpy as np
    import torch
    from scripts import fire_plume_full_view as full
    from scripts import fire_plume_full_replay as replay
    from scripts.fire_plume_full_assess import diagnose
    from scripts.fire_refine_data import seal
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs offline vision packages") from exc


def image(t, marked=False, **updates):
    return dict(
        dict(
            site="a",
            group="c",
            event="fire",
            t=t,
            stamp=10000 + t,
            split="train",
            size=[960, 640],
            digest=str(t),
            box=[0.45, 0.45, 0.55, 0.55] if marked else None,
        ),
        **updates,
    )


class Pairs(unittest.TestCase):
    def test_fixed_view_and_nearest_older_observation(self):
        rows = [
            image(-901),
            image(-900),
            image(-310),
            image(-299),
            image(0, True),
            image(60, True),
            image(61, True),
        ]
        self.assertEqual(full.pairs(rows, [True] * 7), [[(4, 2), (5, 2)], [(6, 2)]])
        self.assertEqual(
            full.pairs(rows, [True, True, False, True, True, True, False]),
            [[(4, 1), (5, 1)], []],
        )

    def test_no_collision_duplicate_or_changed_view(self):
        old = image(-300)
        obs = image(0, True)
        for field, value in [
            ("group", "x"),
            ("site", "b"),
            ("event", "other"),
            ("size", [123, 456]),
            ("digest", "0"),
        ]:
            self.assertEqual(
                full.pairs([{**old, field: value}, obs], [True, True]), [[], []]
            )
        for duplicate in [old, obs]:
            rows = [old, obs, {**duplicate, "digest": "other"}]
            self.assertEqual(full.pairs(rows, [True, True, False]), [[], []])

    def test_no_unmarked_future_or_overlong_pair(self):
        rows = [image(-900), image(0), image(901, True), image(906)]
        self.assertEqual(full.pairs(rows, [True] * 4), [[], []])
        with self.assertRaises(ValueError):
            full.pairs([image(-300), image(1, True, split="valid")], [True, True])

    def test_replayable_pair_order_and_full_coverage(self):
        groups = [[(2, 0), (3, 0), (4, 1)], [(7, 5), (9, 6)]]
        plan = full.schedule(groups)
        np.testing.assert_array_equal(plan, full.schedule(groups))
        for col, group in enumerate(groups):
            first = plan.reshape(-1, 2, 2)[: len(group), col, :]
            self.assertEqual(set(map(tuple, first)), set(group))
        with self.assertRaises(ValueError):
            full.schedule([[], groups[1]])


class Training(unittest.TestCase):
    def test_rival_on_marked_frame_cannot_be_suppressed_as_a_negative(self):
        out = torch.zeros(2, 6, 13, 13)
        out[0, 0, 6, 12] = 5
        out[1, 0, 6, 9] = 4
        out.requires_grad_()
        loss = full.competition(out, torch.tensor([[0.49, 0.49, 0.51, 0.51]]))
        loss.backward()
        self.assertLess(out.grad[0, 0, 6, 6], 0)
        self.assertLess(out.grad[0, 5, 6, 6], 0)
        self.assertEqual(out.grad[0, :, 6, 12].abs().sum(), 0)
        self.assertGreater(out.grad[1, 0, 6, 9], 0)
        self.assertGreater(out.grad[1, 5, 6, 9], 0)
        self.assertEqual(out.grad[:, 1:5].abs().sum(), 0)

    def test_ranking_compares_each_view_to_its_own_history(self):
        score = torch.randn(4, 6, 10, 20, generator=torch.Generator().manual_seed(56))
        y = torch.tensor([[0.0, 0.0, 0.0005, 0.0001], [0.81, 0.3, 1.0, 0.98]])
        a = full.competition(score, y)
        b = full.competition(score[:2], y[:1])
        c = full.competition(score[2:], y[1:])
        self.assertTrue(torch.isfinite(a))
        torch.testing.assert_close(a, (b + c) / 2)
        with self.assertRaises(ValueError):
            full.competition(score[:3], y)

    def test_batch_norm_preserved_with_trainable_gradient(self):
        net = torch.nn.Sequential(torch.nn.BatchNorm2d(9), torch.nn.Conv2d(9, 6, 1))
        rows = [image(-400), image(2, True)]
        frames = np.full((2, 16, 16, 8), 127, dtype=np.uint8)
        before = net[0].running_mean.clone()
        loss = full.full_view(net, rows, frames, [(1, 0)], "cpu")
        loss.backward()
        self.assertTrue(net.training and net[0].training)
        torch.testing.assert_close(net[0].running_mean, before)
        self.assertGreater(net[-1].weight.grad.abs().sum(), 0)

    def test_cannot_load_prediction_under_different_weights_or_partial_groups(self):
        with TemporaryDirectory() as folder:
            data = Path(folder) / "replay"
            data.mkdir()
            policy = seal(data / "protocol.json", replay.policy("one"))
            groups = dict.fromkeys(replay.replay.GROUPS, "digest")
            key = seal(data / "index.json", dict(policy=policy, parts=groups))
            replay.verify(data.parent, "one", key)
            with self.assertRaises(ValueError):
                replay.verify(data.parent, "two", key)
            groups.pop("timeline")
            (data / "index.json").unlink()
            key = seal(data / "index.json", dict(policy=policy, parts=groups))
            with self.assertRaises(ValueError):
                replay.verify(data.parent, "one", key)


class Attribution(unittest.TestCase):
    def test_hold_center_or_size_fixed_and_keep_the_original_decision(self):
        truth = [0.3, 0.3, 0.5, 0.5]
        for label, guess in [
            ("located", truth),
            ("center", [0.61, 0.3, 0.81, 0.5]),
            ("size", [0.38, 0.38, 0.42, 0.42]),
            ("both", [0.68, 0.1, 0.76, 0.16]),
            ("invalid", [0, 0, 1, 1]),
            ("invalid", None),
        ]:
            self.assertEqual(diagnose(guess, truth), label)
