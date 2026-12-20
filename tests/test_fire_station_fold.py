"""Synthetic split, review-budget and feature-isolation tests for the smoke site study."""

import unittest

try:
    import numpy as np
    import torch
    from scripts import fire_station_fold as fold, fire_station_eval as study, fire_station_extra as extra
    from scripts import fire_station_queue as queue
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL", "torch", "safetensors", "onnx", "onnxruntime", "scipy"):
        raise
    raise unittest.SkipTest("requires local smoke model dependencies") from exc

BOX = [.1, .2, .11, .22]
FAR = [.7, .5, .8, .6]


def row(i, site, date):
    return dict(site=site, event=date, group=f"group{i}", digest=f"key{i}")


class SiteIsolation(unittest.TestCase):
    def test_all_rows_held_once_purge_cross_site_days(self):
        rows = [row(i, str(i//2), f"202403{i+1:02}") for i in range(14)]
        rows[8]["event"] = "2024-03-02"
        rows[9]["site"] = " 4 "
        splits = fold.folds(rows)
        self.assertEqual(sorted(r["digest"] for _, sample in splits for r in sample),
                         sorted(r["digest"] for r in rows))
        for train, held in splits:
            fold.disjoint(train, held)
            if rows[1] in held:
                self.assertNotIn(rows[8], train)
            self.assertEqual(rows[8] in held, rows[9] in held)

    def test_labels_and_input_order_do_not_choose_a_fold(self):
        rows = [row(i, str(i%9), f"202402{i+1:02}") for i in range(18)]
        first = fold.folds(rows)
        alternate = fold.folds([dict(r, box=BOX if i%2 else None) for i, r in enumerate(rows[::-1])])
        self.assertEqual([{r["digest"] for r in held} for _, held in first],
                         [{r["digest"] for r in held} for _, held in alternate])

    def test_site_day_group_and_digest_ambiguity(self):
        sample = row(1, "Alpha", "2024-01-02")
        other = row(2, "Bravo", "20240103")
        for k, v in (("digest", "key1"), ("group", "group1"), ("site", "alpha "), ("event", "20240102")):
            with self.assertRaises(ValueError):
                fold.disjoint([sample], [dict(other, **{k: v})])
        with self.assertRaises(ValueError):
            fold.folds([sample, sample, other], 2)

    def test_proxy_controls_never_given_to_held_model(self):
        items = [dict(key="key1", control=False), dict(key="key1", control=True, source=["key2", 0])]
        bundle = items, torch.tensor([[1], [2]])
        rows = [row(1, "alpha", "20240101")]
        held, features = fold.choose(bundle, rows, False)
        self.assertEqual((len(held), features.tolist()), (1, [[1]]))
        with self.assertRaises(ValueError):
            fold.choose(bundle, rows, True)

    def test_rival_cannot_come_from_another_frame(self):
        truth = [dict(digest="a", box=BOX), dict(digest="b", box=BOX)]
        items = [dict(key="a", box=BOX, aux=[-.1], control=False),
                 dict(key="a", box=FAR, aux=[-.4], control=False),
                 dict(key="b", box=FAR, aux=[0.], control=False)]
        pairs, _ = fold.rivals(truth, items)
        self.assertEqual(pairs.tolist(), [[0, 1]])

    def test_screen_uses_both_hash_distance_and_brightness(self):
        bits = np.zeros((32, 32), dtype=np.float32)
        archive = {"key": (0, bits)}
        self.assertTrue(extra.repeated("copy", (1, bits), archive))
        self.assertFalse(extra.repeated("copy", (1, bits+45), archive))
        self.assertTrue(extra.repeated("key", (999, bits+45), archive))


class QueueFairness(unittest.TestCase):
    def test_first_slots_cannot_come_from_an_existing_alert_or_unknown(self):
        truth = dict(a=[BOX], b=[], c=None, d=[BOX], e=[BOX])
        primary = dict.fromkeys(truth)
        primary["a"] = BOX
        pred = {k: dict(score=10-i, before=BOX if k != "d" else FAR)
                for i, k in enumerate(("a", "c", "b", "d", "e"))}
        result = study.queue(pred, truth, primary, 3)
        self.assertEqual([x["key"] for x in result["rows"]], ["b", "d", "e"])
        self.assertEqual((result["correct"], result["off_target"], result["clear"]), (1, 1, 1))
        with self.assertRaises(ValueError):
            study.queue(pred, truth, primary, 4)

    def test_budgets_use_all_frames_not_just_detections(self):
        rows = [dict(digest=str(i), box=BOX) for i in range(11)]
        best = {str(i): dict(score=1, before=BOX) for i in range(5)}
        self.assertEqual(fold.account(rows, best)["20"]["presented"], 3)
        self.assertEqual(fold.account(rows, best)["40"]["tiny"], 5)
        with self.assertRaises(ValueError):
            fold.account(rows, {"1": best["1"]})

    def test_fixed_priority_and_earliest_tie_break(self):
        def trial(epoch, correct, clear, tiny):
            return dict(epoch=epoch, report={str(k): dict(
                correct=correct, clear=clear, tiny=tiny, presented=12) for k in (10, 20, 40)})
        data = [trial(1, 5, 2, 3), trial(2, 5, 1, 3), trial(3, 5, 1, 3), trial(4, 4, 0, 4)]
        results = fold.selection({m: [data] for m in fold.METHODS})
        self.assertEqual(results["rank"]["epoch"], 2)


class RuntimeAgreement(unittest.TestCase):
    def test_different_box_and_different_result_are_distinct(self):
        expected = dict(cuts=dict(strict=dict(limit=1.)), rows={"a": dict(score=2., before=BOX)})
        shifted = [.101, .2, .111, .22]
        actual = {"a": dict(before=shifted, score=2., prompt=True)}
        self.assertEqual(queue.compare(expected, actual)["alerts"], ["a"])
        report = queue.decision_effects(expected, actual, {"a": [BOX]})[0]
        self.assertFalse(report["prompt_changed"])
        self.assertFalse(report["localization_changed"])
        actual["a"]["before"] = FAR
        self.assertTrue(queue.decision_effects(expected, actual, {"a": [BOX]})[0]["localization_changed"])

    def test_crossing_threshold_and_missing_truth(self):
        expected = dict(cuts=dict(strict=dict(limit=1.)), rows={"a": dict(score=1., before=BOX)})
        actual = {"a": dict(before=BOX, score=1.001, prompt=True)}
        evidence = queue.decision_effects(expected, actual, {})[0]
        self.assertTrue(evidence["prompt_changed"])
        self.assertIsNone(evidence["localization_changed"])
        actual["a"]["prompt"] = False
        with self.assertRaises(ValueError):
            queue.compare(expected, actual)

    def test_one_sided_absence_of_proposals_fails(self):
        with self.assertRaises(ValueError):
            queue.compare(dict(cuts=dict(strict=dict(limit=1.)), rows={"a": None}),
                          {"a": dict(before=BOX, score=.2, prompt=False)})
