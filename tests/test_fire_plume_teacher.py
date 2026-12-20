"""Synthetic tests for training-only references and the offline smoke localization audit."""

import unittest

try:
    import numpy as np
    import torch
    from scripts import fire_plume_teacher as fit
    from scripts import fire_plume_teacher_trace as audit
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs the offline computer vision environment") from exc


def trio(now=0, delta=60, prior=-300):
    return [
        dict(
            event="e",
            site="s",
            group="g",
            split="train",
            size=[960, 640],
            stamp=1000 + t,
            t=t,
            digest=str(i),
            box=[0.3, 0.25, 0.4, 0.4] if i else None,
        )
        for i, t in enumerate((prior, now, now + delta))
    ]


class TrainingPairs(unittest.TestCase):
    def test_inclusive_times_use_earliest_event_clock(self):
        for times in [(0, 54, -900), (60, 66, -300)]:
            self.assertEqual(fit.triplets(trio(*times)), {1: (0, 2)})
        for times in [(-1,), (61,), (0, 53), (0, 67), (0, 60, -299), (0, 60, -901)]:
            self.assertEqual(fit.triplets(trio(*times)), {}, times)
        rows = trio(60)
        other = dict(rows[1], site="s2", stamp=999, t=0, digest="x")
        self.assertEqual(fit.triplets(rows + [other]), {})
        earlier = dict(rows[0], stamp=600, t=-400, digest="old")
        self.assertEqual(fit.triplets(rows + [earlier]), {1: (0, 2)})

    def test_pairs_require_distinct_images_and_one_overlapping_later_mark(self):
        for change in [
            dict(event="e2"),
            dict(site="s2"),
            dict(group="g2"),
            dict(size=[800, 600]),
            dict(digest="1"),
            dict(digest="0"),
            dict(box=[0.4, 0.25, 0.5, 0.4]),
        ]:
            rows = trio()
            rows[2].update(change)
            self.assertEqual(fit.triplets(rows), {}, change)
        rows = trio()
        second = dict(rows[2], digest="x", stamp=1061, t=61)
        self.assertEqual(fit.triplets(rows + [second]), {})
        for r in rows:
            self.assertEqual(fit.triplets(rows + [dict(r, digest="x", box=None)]), {})

    def test_partitions_cannot_share_event_station_or_photo(self):
        row = trio()[1]
        other = dict(row, event="e2", site="s2", digest="x", split="valid")
        fit.separate([[row], [other]])
        with self.assertRaises(ValueError):
            fit.triplets([row, other])
        for key in ("event", "site", "digest"):
            with self.assertRaises(ValueError):
                fit.separate([[row], [dict(other, **{key: row[key]})]])

    def test_repeated_draws_have_equal_total_weight_per_event(self):
        rows = [dict(event=e) for e in "aabc"]
        bank = {i: torch.ones(2, 3) for i in range(3)}
        plan = np.array([[[0, 0, 1, 3], [0, 1, 2, 3]]])
        hints = fit.hints(bank, rows, plan)
        self.assertEqual(hints[3][1], 0)
        for event in "ab":
            total = sum(hints[i][1] for i in plan.flat if rows[i]["event"] == event)
            self.assertAlmostEqual(total, sum(fit.base.COUNTS[:2]))
        with self.assertRaises(ValueError):
            fit.hints(bank, rows, plan[:, :1])


class FrozenTeacher(unittest.TestCase):
    def test_same_forward_and_no_teacher_gradient_or_batch_updates(self):
        rows = trio()
        images = np.random.default_rng(8).integers(
            0, 256, (3, 640, 960, 8), dtype=np.uint8
        )
        store = images, [False, True, True], None
        pairs = fit.triplets(rows)
        with torch.random.fork_rng(devices=[]):
            net = fit.networks.extend(fit.networks.base.model("cpu"))
        with self.assertRaises(ValueError):
            fit.references(net, rows, store, pairs, "cpu")
        net.eval()
        state = {k: v.clone() for k, v in net.state_dict().items()}
        x = torch.from_numpy(images[:2, :64, :96])
        available = torch.tensor([True, False])
        truth = torch.tensor([[1, 0.4, 0.5, 0.2, 0.2], [0, 0, 0, 0, 0]])
        with torch.no_grad():
            y = fit.networks.encode(x, available)
            z = fit.features(net, y)
            torch.testing.assert_close(
                torch.cat([net.center(z), net.shape(z)], 1), net(y)
            )
        bank = fit.references(net, rows, store, pairs, "cpu")
        self.assertFalse(bank[1].requires_grad)
        torch.testing.assert_close(net.state_dict(), state, rtol=0, atol=0)
        # Force a grad-enabled target to catch accidental backprop through the teacher.
        target = bank[1].requires_grad_()
        plain = fit.update(net, (x, available, truth), "cpu", None)
        guided = fit.update(net, (x, available, truth), "cpu", [(target, 1.0)])
        self.assertGreater(guided.item(), plain.item())
        (guided - plain).backward()
        self.assertIsNone(target.grad)
        grad = net.stem[0][0].weight.grad
        self.assertTrue(torch.isfinite(grad).all() and grad.abs().sum() > 0)


class Localization(unittest.TestCase):
    def test_flat_maximum_and_flat_shoulder(self):
        scores = np.zeros((8, 8), dtype=np.float32)
        scores[1, 1:3] = 2
        scores[5, 3:6] = [3, 3, 4]
        np.testing.assert_array_equal(audit.maxima(scores), [45, 9])

    def test_dense_match_lost_at_peak_or_top_twenty(self):
        frame = np.zeros((6, 32, 32), dtype=np.float32)
        frame[3:5] = np.log(1 / 6)  # one cell wide and high
        frame[0, 2:27:6, 2:27:6] = np.arange(25, 0, -1).reshape(5, 5)
        expected = fit.networks.decode(frame, 20)["quality"]

        def inspect(x, y):
            box = [x / 32, y / 32, (x + 1) / 32, (y + 1) / 32]
            result = audit.trace(frame, box, expected)
            self.assertTrue(result["grid"])
            return result["peak"]

        self.assertEqual(inspect(26, 20), 20)
        self.assertEqual(inspect(2, 26), 21)
        self.assertIsNone(inspect(3, 2))
        with self.assertRaises(ValueError):
            audit.trace(frame, expected[0]["box"], expected[::-1])

    def test_funnel_requires_all_stages_on_same_frame_and_deduplicates_events(self):
        def case(event, ready=True, allowed=True, grid=True, peak=1, shown=True):
            result = dict(grid=grid, peak=peak, shown=shown)
            return dict(
                event=event, ready=ready, allowed=allowed, methods={"m": result}
            )

        cases = [
            case("a", ready=False),
            case("b", allowed=False),
            case("c", grid=False),
            case("d", peak=None),
            case("e", peak=21),
            case("f", peak=20),
            case("g", shown=False),
            case("g", ready=False),
            case("h"),
            case("h"),
        ]
        result = audit.funnel(cases, "m")
        for i, k in enumerate(
            "annotated usable free grid peak top20 first shown".split()
        ):
            self.assertEqual(result[k], list("abcdefgh"[i:]), k)
