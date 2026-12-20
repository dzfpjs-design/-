"""Offline localization, absence of history, split integrity and workload regressions."""

from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

try:
    import numpy as np
    import cv2
    import torch
    from scripts import fire_plume_quality as detector
    from scripts import fire_plume_quality_fit as fit
    from scripts import fire_plume_quality_replay as replay
    from scripts import fire_plume_quality_assess as audit
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs the offline computer vision environment") from exc


BOX = [0.25, 0.25, 0.4, 0.4]
OTHER = [0.1, 0.1, 0.18, 0.18]


def row(event, t, stamp, box=BOX, split="train"):
    return dict(
        event=event, t=t, stamp=stamp, box=box, split=split, group="a", size=[960, 640]
    )


class GroundTruth(unittest.TestCase):
    def test_earliest_camera_clock_includes_exact_sixty_separately(self):
        rows = [
            row("a", 0, 500),
            row("a", 0, 560),
            row("a", 0, 720),
            row("a", -300, 200, None),
            row("a", -300, 201, None),
        ]
        ids, _ = fit.pools(rows)
        self.assertEqual(ids, [[0], [1], [2], [3]])
        with self.assertRaises(ValueError):
            fit.pools(rows + [row("a", 0, 500, split="timeline")])

    def test_no_detection_needed_for_training_and_each_positive_is_sampled(self):
        buckets = [list(range(28)), list(range(28, 58)), list(range(58, 419)), [420]]
        plan = fit.schedule(buckets)
        self.assertEqual(set(plan.flatten()), set(range(419)))
        np.testing.assert_array_equal(plan, fit.schedule(buckets))

    def test_all_channels_resize_including_non_integral_downsample(self):
        x = np.random.default_rng(0).integers(0, 256, (320, 320, 8), dtype=np.uint8)
        tile = fit.crop(x, 0, 0, 320, True)
        for k in range(8):
            a = cv2.resize(
                x[:, ::-1, k], (fit.SIDE, fit.SIDE), interpolation=cv2.INTER_AREA
            )
            np.testing.assert_allclose(tile[:, :, k], a, atol=1)

    def test_tiny_and_boundary_targets_survive_sampling_and_reflection(self):
        rng = np.random.default_rng(100)
        for box in ([0, 0, 0.003, 0.006], [0.9, 0.96, 1, 1], [0.06, 0.3, 0.68, 0.9]):
            for _ in range(10):
                args = fit.origin(box, rng)
                p = fit.label(box, *args, False)
                f = fit.label(box, *args, True)
                self.assertGreater(p[3] * p[4], 0)
                self.assertAlmostEqual(p[1] + f[1], 1)
                self.assertEqual(p[2:], f[2:])
                self.assertAlmostEqual(p[3] * args[2], (box[2] - box[0]) * fit.W)

    def test_previous_crops_withdrawn_cannot_affect_single_image(self):
        x = torch.ones((2, 8, 12, 8), dtype=torch.uint8)
        x[1, :, :, 4:] = 255
        z = detector.encode(x, torch.tensor([False, False]))
        self.assertTrue(torch.equal(z[0], z[1]))
        self.assertTrue((z[:, 4:8] == 0).all() and (z[:, 8] == 1).all())
        x[:, :, :, 4:] = 128
        z = detector.encode(x, torch.tensor([True, False]))
        self.assertTrue(torch.equal(z[0, :8], z[1, :8]))
        self.assertFalse(torch.equal(z[0, 8], z[1, 8]))

    def test_single_input_rebuilds_identical_current_channels(self):
        img = np.random.default_rng(10).integers(0, 256, (36, 48, 3), dtype=np.uint8)
        payload = cv2.imencode(".jpg", img)[1].tobytes()
        arr = detector.current(payload, [48, 36])
        y, _, c = detector.site.geometry(payload, [48, 36])
        for j, plane in enumerate(
            [
                y,
                c,
                detector.site.delta(y, cv2.blur(y, (11, 11)), 4.0),
                detector.site.detail(y),
            ]
        ):
            np.testing.assert_array_equal(arr[:, :, j], plane)
        self.assertTrue((arr[:, :, 4:] == 128).all())


class Localization(unittest.TestCase):
    def test_overlap_with_enclosing_rectangle_and_disjoint_boxes(self):
        zero = torch.tensor([0.0, 1.0, 3.0])
        two = torch.full_like(zero, 2)
        iou, g = detector.overlap((zero, torch.zeros_like(zero), two, two), two, two)
        np.testing.assert_allclose(iou, [1.0, 1 / 3, 0.0])
        self.assertLess(g[2], 0)

    def test_tiny_object_supervises_quality_size_and_heat_between_cells(self):
        raw = torch.zeros((2, 6, 10, 12), requires_grad=True)
        labels = torch.tensor(
            [[1.0, 0.5, 0.5, 0.002, 0.003], [0.0, 0.0, 0.0, 0.0, 0.0]]
        )
        cost = detector.loss(raw, labels)
        cost.backward()
        self.assertTrue(torch.isfinite(raw.grad).all())
        self.assertGreater(raw.grad[0, 3:5].abs().sum(), 0)
        self.assertGreater(raw.grad[0, 5].abs().sum(), 0)
        self.assertTrue((raw.grad[0, 0, 4:6, 5:7] < 0).all())
        self.assertTrue((raw.grad[1, 1:5] == 0).all())

    def test_quality_can_prefer_a_less_confident_center(self):
        frame = np.zeros((6, 32, 32), np.float32)
        frame[0].fill(-8)
        frame[0, 6, 6], frame[0, 22, 22] = 6.0, 4.0
        frame[5, 6, 6], frame[5, 22, 22] = -4.0, 4.0
        first = detector.decode(frame)
        mixed = detector.decode(frame, 20)
        self.assertLess(first["center"][0]["box"][0], 0.25)
        self.assertGreater(first["quality"][0]["box"][0], 0.5)
        for k in first:
            self.assertEqual(first[k][0], mixed[k][0])
        frame[1, 0, 0] = np.nan
        with self.assertRaises(ValueError):
            detector.decode(frame)


def observation(state="ok", score=0.8, **updates):
    r = dict(
        good=True,
        state=state,
        current=None,
        alarm=False,
        follow=False,
        photo=dict(extra=None, ready=state == "ok"),
    )
    r.update(updates)
    entry = dict(
        state=state,
        predictions={h: [dict(score=score, box=BOX)] for h in detector.HEADS},
    )
    cuts = {
        h: dict(single=dict(limit=0.7), temporal=dict(limit=0.4))
        for h in detector.HEADS
    }
    return r, entry, cuts


class OperatorWork(unittest.TestCase):
    def test_static_path_does_not_inherit_temporal_permission_or_limit(self):
        for state in ("alignment", "history"):
            for shell in (True, False):
                r, p, c = observation(state)
                if not shell:
                    r.pop("state")
                selected = audit.choices(r, p, c)
                self.assertFalse(selected["quality"]["ready"])
                self.assertIsNone(selected["quality"]["extra"])
                self.assertEqual(selected["quality_all"]["extra"], BOX)
            self.assertIsNone(
                audit.choices(*observation(state, 0.6))["center_all"]["extra"]
            )
        self.assertEqual(audit.choices(*observation("ok", 0.6))["center"]["extra"], BOX)

    def test_operational_cues_and_bad_frames_are_untouched(self):
        for state in audit.STATES:
            for change in (
                dict(alarm=True),
                dict(current=OTHER),
                dict(follow=True),
                dict(good=False),
            ):
                result = audit.choices(*observation(state, **change))
                for value in result.values():
                    self.assertIsNone(value["extra"])
                    self.assertEqual(value["total"], change.get("current"))

    def test_fixed_volume_changes_only_locations(self):
        result = audit.choices(
            *observation(score=0.1, photo=dict(extra=OTHER, ready=True))
        )
        self.assertIsNone(result["center"]["extra"])
        self.assertEqual(result["center_fixed"]["extra"], BOX)
        self.assertFalse(audit.choices(*observation())["center_fixed"]["extra"])

    def test_two_views_of_one_event_cannot_give_two_new_hits(self):
        rows = []
        for event, known in [("a", True), ("a", False), ("b", False)]:
            flags = dict.fromkeys(audit.METHODS, False)
            flags.update(quality=known, quality_all=True)
            rows.append(dict(event=event, located=flags))
        result = audit.compare(rows)
        self.assertEqual(result["quality_all"]["single_only"], ["b"])

    def test_missing_history_and_failed_registration_stay_distinct(self):
        self.assertEqual(replay.reason(([], [], False)), "history")
        self.assertEqual(replay.reason(([1, 2, 3], [], False)), "alignment")
        self.assertEqual(replay.reason(([1, 2, 3], ["a"] * 3, True)), "ok")
        with self.assertRaises(ValueError):
            replay.reason(([1, 2], [], False))

    def test_recovery_rejects_swapped_or_corrupt_images_and_inconsistent_modes(self):
        _, item, _ = observation("history")
        entry = dict(start=0, policy="pin", outputs=[item], watches=["a"])
        cases = ([dict(watch="a")], [([], [], False)], 0, "pin", 1)
        self.assertEqual(replay.validate(entry, *cases), [item])
        for updates in (
            dict(watches=["b"]),
            dict(start=1),
            dict(policy="wrong"),
            dict(outputs=[]),
        ):
            with self.assertRaises(ValueError):
                replay.validate(dict(entry, **updates), *cases)
        item["state"] = "alignment"
        with self.assertRaises(ValueError):
            replay.validate(entry, *cases)

    def test_checkpoint_loss_does_not_silently_restart_training(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            fit.commit_epoch(
                path,
                1,
                dict(
                    protocol="run",
                    arm="overlap",
                    history=[dict(epoch=1)],
                    scheduler=dict(last_epoch=fit.STEPS),
                ),
            )
            self.assertTrue(fit.resume(path, "run", "overlap"))
            with self.assertRaises(ValueError):
                fit.resume(path, "wrong", "overlap")
            (path / "resume-1.pt").write_bytes(b"interrupted")
            with self.assertRaises(ValueError):
                fit.resume(path, "run", "overlap")


class Combinations(unittest.TestCase):
    def test_corroboration_requires_a_real_match_and_two_passes(self):
        reference = dict(extra=BOX, ready=True)
        good = audit.choices(*observation(photo=reference))
        self.assertEqual(good["corroborated"]["extra"], BOX)
        disagree = audit.choices(*observation(photo=dict(extra=OTHER, ready=True)))
        self.assertIsNone(disagree["corroborated"]["extra"])
        missing = audit.choices(*observation())
        self.assertIsNone(missing["corroborated"]["extra"])
        weak = audit.choices(*observation(score=0.39, photo=reference))
        self.assertIsNone(weak["corroborated"]["extra"])
        self.assertEqual(weak["nearby"]["extra"], BOX)

    def test_new_solo_hints_only_increase_missing_input_workload(self):
        rows = []
        for state in audit.STATES:
            r, p, c = observation(state)
            r["input_state"] = state
            r["context"] = r["history"] = r["photo"]
            r.update(audit.choices(r, p, c))
            rows.append(r)
        stats = audit.stratify(rows)
        self.assertEqual(stats["history"]["methods"]["quality"]["extra"], 0)
        self.assertEqual(stats["alignment"]["methods"]["quality_all"]["extra"], 1)
        self.assertEqual(
            stats["ok"]["methods"]["quality_all"], stats["ok"]["methods"]["quality"]
        )


class LocalCapacity(unittest.TestCase):
    def test_burst_tracks_never_mix_sources_and_ignore_partial_runs(self):
        from scripts.fire_plume_quality_burst import groups

        rows = [
            dict(group=g, stamp=i, size=[12, 12]) for i in range(11) for g in ("a", "b")
        ]
        meta = [([1, 2, 3], ["a"] * 3, True)] * len(rows)
        meta[4] = ([], [], False)
        batches = groups(rows, meta)
        self.assertEqual(len(batches), 3)
        self.assertEqual(len({k for batch in batches for k in batch}), 15)
        for batch in batches:
            self.assertNotIn(4, batch)
            self.assertEqual(len({rows[i]["group"] for i in batch}), 1)
            self.assertEqual(rows[batch[-1]]["stamp"] - rows[batch[0]]["stamp"], 4)
        rows[-3]["stamp"] = 300
        rows[-1]["stamp"] = 301
        self.assertEqual(len(groups(rows, meta)), 2)

    def test_inadequate_input_cannot_fill_a_burst_by_repeating_images(self):
        from scripts.fire_plume_quality_burst import plan

        pools = {"early": [[i] for i in range(3)], "empty": [], "late": [[2], [4]]}
        jobs = plan(pools, 4)
        self.assertEqual(len({(k, b[0]) for k, b in jobs}), 4)
        with self.assertRaises(ValueError):
            plan(pools, 6)

    def test_missing_result_does_not_count_as_a_completed_slot(self):
        from scripts.fire_plume_quality_burst import summary

        with self.assertRaises(ValueError):
            summary([])
