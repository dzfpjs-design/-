"""Synthetic inputs only. Check augmentation, timeline ownership and first-call attribution."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import numpy as np
    import torch
    from scripts import fire_plume_faint as fit, fire_plume_faint_score as score
    from scripts.fire_refine_data import seal
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs offline vision packages") from exc


TARGET = [0.44, 0.44, 0.46, 0.47]
OTHER = [0.1, 0.2, 0.3, 0.4]


def row(t, **change):
    result = dict(split="train", site="a", group="south", size=[960, 640],
                  digest=str(t), stamp=1000 + t, t=t, event="day", box=TARGET if t >= 0 else None)
    result.update(change)
    return result


def event(i, t, box, truth=TARGET, group="a", lag=None, on=None):
    return dict(id=i, event="group1", group=group, t=t, lag=t if lag is None else lag,
                boxes=[truth] if truth else [], prompts={"trial": dict(
                    on=bool(box) if on is None else on, box=box)})


class FaintTraining(unittest.TestCase):
    def trial(self, rows, ok=None):
        with patch.object(fit, "stable", return_value=True):
            return fit.partners(rows, [None] * len(rows), ok or [True] * len(rows))

    def test_references_are_unique_past_views_with_two_time_gaps(self):
        self.assertEqual(self.trial([row(-480), row(-300), row(60)]), {2: (1, 0)})
        self.assertEqual(self.trial([row(-480), row(-300), row(61)]), {})
        self.assertEqual(self.trial([row(-479), row(-300), row(0)]), {})
        self.assertEqual(self.trial([row(-901), row(-300), row(0)]), {})
        self.assertEqual(self.trial([row(-480), row(-300), row(0)], [False, True, True]), {})

    def test_training_rejects_other_splits_and_mismatched_lengths(self):
        with self.assertRaises(ValueError):
            self.trial([row(-480), row(-300), row(0, split="valid")])
        with self.assertRaises(ValueError):
            fit.partners([row(0)], [], [True])

    def test_no_cross_view_duplicate_or_marked_carriers(self):
        for change in (dict(group="west"), dict(site="b"), dict(size=[960, 639]),
                       dict(event="day2"), dict(digest="0"), dict(box=OTHER)):
            self.assertEqual(self.trial([row(-480, **change), row(-300), row(0)]), {})
        self.assertEqual(self.trial([row(-480), row(-480), row(-300), row(0)]), {})

    def test_reject_failed_alignment_and_corner_drift(self):
        a = np.zeros((640, 960, 8), np.uint8)
        for matrix, good in ((None, False), (np.eye(2, 3), True),
                             (np.array([[1, 0, 1], [0, 1, 0]]), True),
                             (np.array([[1.002, 0, 0], [0, 1, 0]]), False)):
            with patch.object(fit.registration, "estimate", return_value=(matrix, "test")):
                self.assertEqual(fit.stable(a, a), good)
        with patch.object(fit, "stable", side_effect=[True, True, False]):
            self.assertFalse(fit.partners([row(-480), row(-300), row(0)], [a]*3, [True]*3))

    def test_pair_same_crop_label_and_symmetric_attenuation(self):
        rows = [row(0), row(-300), row(-480)]
        images = [np.full((640, 960, 8), c, np.uint8) for c in (220, 20, 120)]
        batches = []
        for arm in fit.ARMS:
            batch = (torch.zeros(4, 256, 256, 8, dtype=torch.uint8), torch.zeros(4, dtype=torch.bool),
                     torch.tensor([[1., 0, 0, 0, 0], [0.] * 5] * 2))
            n = fit.paired_batch(batch, arm, rows, images, {0: (1, 2)}, [0, 2],
                                 np.random.default_rng(2))
            self.assertEqual(n, 1)
            self.assertEqual(batch[1].tolist(), [True, True, False, False])
            self.assertFalse(batch[0][2:].any())
            self.assertTrue((batch[2][0] > 0).all())
            self.assertFalse(batch[2][1].any())
            batches.append(batch)
        real, mixed = batches
        self.assertTrue(torch.equal(real[2], mixed[2]))
        self.assertTrue((real[0][0] == 220).all() and (real[0][1] == 20).all())
        self.assertTrue((mixed[0][0] + mixed[0][1] == 240).all())
        self.assertIn(mixed[0][0, 0, 0, 0].item(), (160, 175, 190))
        with self.assertRaises(ValueError):
            fit.mix(images[0], images[1], 0.0)

    def test_swapped_model_and_incomplete_groups_are_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = seal(root / "replay.json", dict(models="abc", indexes={"paired": "a"}))
            with self.assertRaises(ValueError):
                score.trial.verify(root, "abc", record)
            with self.assertRaises(ValueError):
                score.trial.verify(root, "def", record)
            with self.assertRaises(ValueError):
                fit.restore(root, seal(root / "models.json", dict(arms={})), "paired")


class FirstLocation(unittest.TestCase):
    def decision(self, *rows):
        return score.first(rows, "trial", "lag")

    def test_first_is_order_independent_and_cannot_be_repaired(self):
        for t, expected in [(-1, "prior"), (0, "wrong")]:
            a, b = event(0, t, OTHER), event(1, 60, TARGET, group="b")
            self.assertEqual(self.decision(a, b), self.decision(b, a))
            self.assertEqual(self.decision(b, a)["status"], expected)

    def test_mixed_simultaneous_views_not_selectively_counted(self):
        a = event(3, 0, TARGET)
        for other in (event(2, 0, OTHER, group="b"), event(2, 0, TARGET, None, "b")):
            self.assertEqual(self.decision(a, other), dict(status="mixed", at=0, frames=[2, 3]))
        self.assertEqual(self.decision(a, event(1, 0, TARGET, group="b"))["status"], "under_60")

    def test_prior_followup_without_localization_blocks_strict_credit(self):
        a = event(1, 0, None, on=True)
        self.assertEqual(self.decision(a, event(2, 60, TARGET))["status"], "unknown")
        self.assertEqual(self.decision(event(1, -1, None, on=True), a)["status"], "prior")

    def test_missing_label_is_not_a_negative_or_a_hit(self):
        self.assertEqual(self.decision(event(1, 0, TARGET, None))["status"], "no_reference")
        self.assertEqual(self.decision(event(1, 0, TARGET, None),
                                       event(2, 60, TARGET))["status"], "unknown")

    def test_boundaries_and_exact_half_overlap(self):
        self.assertEqual(self.decision(event(0, 60, [0, 0, 0.5, 1], [0, 0, 1, 1]))["status"], "at_60")
        self.assertEqual(self.decision(event(0, 0, None), event(1, 61, TARGET))["status"], "missed")

    def test_late_second_camera_does_not_move_archive_zero(self):
        rows = [event(1, 0, None), event(2, 0, TARGET, group="b", lag=20042)]
        views = score.summaries(rows, ["trial"], True)["trial"]
        cases = score.summaries(rows, ["trial"], False)["trial"]
        self.assertEqual((views["n"], cases["n"]), (2, 1))
        self.assertEqual(cases["counts"], {"missed": 1})
        self.assertEqual(views["counts"], {"missed": 1, "under_60": 1})

    def test_original_photo_stamp_and_truth_must_match(self):
        label = row(0, box_status="annotated")
        state = dict(label, lag=0, boxes=[TARGET], alarm=False, follow=False, current=None)
        state.update({m: dict(total=None) for m in (*score.METHODS, *score.EQUAL)})
        original = dict(at=1000, key="0", source="window", group="south",
                        results={k: None for k in score.REFERENCE})
        score.reference(state, label, original, 1000, 1)
        for change in (dict(key="other"), dict(source="day"), dict(at=1001), dict(group="west")):
            with self.assertRaises(ValueError):
                score.reference(state, label, dict(original, **change), 1000, 1)
        with self.assertRaises(ValueError):
            score.reference(dict(state, boxes=[OTHER]), label, original, 1000, 1)


class TerrainRecovery(unittest.TestCase):
    def setUp(self):
        from scripts import fire_plume_faint_persist as monitor
        self.watch = monitor
        self.sky = monitor.horizon
        self.base = dict(alarm=False, follow=False, current=None, good=True)

    def test_never_replaces_alarm_followup_visible_cue_or_bad_image(self):
        for change in (dict(alarm=True), dict(follow=True), dict(current=OTHER), dict(good=False)):
            extras = self.sky.choices(dict(self.base, **change), TARGET, TARGET, 0.1)
            self.assertFalse(any(extras.values()))

    def test_boundary_missing_and_visible_foot(self):
        for offset, foot, center in ((None, None, None), (-0.01, None, None),
                                     (0, TARGET, None), (0.1, TARGET, TARGET)):
            result = self.sky.choices(self.base, OTHER, TARGET, offset)
            self.assertEqual(result["faint_foot"], foot)
            self.assertEqual(result["faint_center"], center)
            self.assertEqual(result["center"], OTHER)
        with self.assertRaises(ValueError):
            self.sky.choices(self.base, None, TARGET, float("nan"))

    def test_cross_camera_gap_and_same_photo_are_not_recurrence(self):
        last = dict(stamp=0, group="e", size=[640, 360], watch="a")
        now = dict(last, watch="b", stamp=60)
        for change in (dict(group="n"), dict(size=[640, 480]), dict(watch="a"),
                       dict(stamp=47), dict(stamp=73), dict(stamp=0)):
            self.assertFalse(self.watch.supports((last, TARGET), dict(now, **change), [0], TARGET))
        for refs, box in (([0], OTHER), ([], TARGET), ([1, 0], TARGET)):
            self.assertFalse(self.watch.supports((last, TARGET), now, refs, box))
        for t in [48, 60, 72]:
            self.assertTrue(self.watch.supports((last, TARGET), dict(now, stamp=t), [0], TARGET))

    def test_no_backdating_on_renewed_cue(self):
        src = [dict(stamp=t, size=[640, 360], group="s", watch=str(t)) for t in (0, 60, 120, 180)]
        rows = [dict(self.base, **v) for v in src]
        meta = [([v["stamp"] - 60], [], True) for v in src]
        traces = [dict(id=i, watch=src[i]["watch"], box=TARGET, offset=-0.01) for i in (0, 1, 3)]
        changes = self.watch.attach(rows, src, meta, traces)
        self.assertEqual(changes, [dict(id=1, prior=0, waited=60)])
        self.assertEqual([r["persistent"]["extra"] for r in rows], [None, TARGET, None, None])
        for bad in ([*traces, traces[0]], [dict(traces[0], watch="no")],
                    [dict(traces[0], id=9)]):
            with self.assertRaises(ValueError):
                self.watch.attach(rows, src, meta, bad)

    def test_earlier_day_and_archive_must_match_actual_camera(self):
        a = dict(digest="abc", stamp=5, group="bh-west")
        earlier = dict(abc=dict(source="day", at=5, group="20261203_bh-w-mobo-c",
                               results=dict(original=dict(region=TARGET))))
        self.assertEqual(self.sky.join("days", a, a, earlier.copy()), TARGET)
        with self.assertRaises(ValueError):
            self.sky.join("timeline", a, a, earlier.copy())
        with self.assertRaises(ValueError):
            self.sky.join("days", a, dict(a, stamp=4), earlier.copy())

    def test_viewer_does_not_credit_past_or_unmarked_images(self):
        from scripts.fire_plume_faint_review import verdict
        p = dict(on=True, box=TARGET)
        self.assertEqual(verdict(p, [], 60), "无位置标注")
        self.assertEqual(verdict(p, [TARGET], -1), "参考时刻前提示")
        self.assertEqual(verdict(p, [TARGET], 0), "位置吻合")
        self.assertEqual(verdict(p, [OTHER], 60), "位置偏离")

    def test_review_only_reads_verified_files_inside_photos(self):
        from scripts.fire_plume_faint_review import picture
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "样本库").mkdir()
            path = root / "outside.jpg"
            path.write_bytes(b"\xff\xd8")
            label = dict(digest=fit.checksum(path.read_bytes()), file="../outside.jpg")
            with self.assertRaises(ValueError):
                picture(root, root, label)
            (root / "样本库" / "image.jpg").write_bytes(b"\xff\xd8abc")
            with self.assertRaises(ValueError):
                picture(root, root, dict(label, file="image.jpg"))
