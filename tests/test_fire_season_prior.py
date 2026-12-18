from importlib.util import find_spec
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

VISION = all(find_spec(k) for k in ("torch", "numpy", "cv2"))
if VISION:
    from scripts import fire_season_prior as prior


@skipUnless(VISION, "需要 CPU 视觉环境")
class TestSeasonPrior(TestCase):
    def test_no_history_is_distinct_from_a_below_threshold_box(self):
        self.assertIsNone(prior.candidate(None))
        for score in (prior.LIMIT-2, prior.LIMIT, prior.LIMIT+2):
            box = [.1, .25, .7, .8]
            pred = dict(score=score, spread=box, peak=[0., 0., 1., 1.])
            self.assertEqual(prior.candidate(pred), {"score": score, "box": box})
        with self.assertRaises(ValueError):
            prior.candidate(dict(score=float("nan"), spread=box))

    def test_original_image_order_and_causality(self):
        frames = [dict(digest=str(i), stamp=t, group="x", site="a")
                  for i, t in enumerate([0, 120, 240, 300])]
        index = {str(i): dict(key=str(i), refs=[]) for i in reversed(range(4))}
        index["3"]["refs"] = ["2", "1", "0"]
        self.assertEqual([r["key"] for r in prior.order(frames, index)], ["0", "1", "2", "3"])
        for refs in (["3", "1", "0"], ["2", "0", "1"], ["1", "2", "0"], ["2", "1"]):
            index["3"]["refs"] = refs
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                prior.order(frames, index)
        index["3"]["refs"] = ["2", "1", "0"]
        frames[0]["group"] = "another"
        with self.assertRaises(ValueError):
            prior.order(frames, index)

    def test_score_order_and_threshold_mark_must_agree(self):
        def result(score):
            return dict(temporal=dict(score=score, spread=[.1, .1, .2, .2]))

        rows = [dict(key="a", output=result(prior.LIMIT-1e-7)),
                dict(key="b", output=result(prior.LIMIT))]
        points = {r["key"]: r["output"] for r in rows}
        self.assertEqual(prior.compare(rows, points)["above"], 1)
        with self.assertRaises(ValueError):
            prior.compare(rows, dict(reversed(list(points.items()))))
        with self.assertRaises(ValueError):
            prior.compare(rows, dict(a=result(prior.LIMIT), b=points["b"]))
        rows = [dict(key="a", output=result(-3.)), dict(key="b", output=result(-3.+1e-7))]
        with self.assertRaises(ValueError):
            prior.compare(rows, dict(a=result(-3.+1e-7), b=result(-3.)))

    @skipUnless(os.getenv("GA_SEASON_PRIOR_ROOT"), "需要封存原始索引")
    def test_all_six_partitions_against_original_camera_indices(self):
        root = Path(os.environ["GA_SEASON_PRIOR_ROOT"])
        folder = root/prior.field.DIRECTORY/"前版对照"
        summary = json.loads((folder/"summary.json").read_bytes())
        plan = json.loads(prior.maps.checked(folder/"plan.json", summary["plan"]))
        self.assertEqual(plan["threshold"], prior.LIMIT)
        self.assertEqual(plan["model"], prior.policy.WEIGHTS["temporal"])
        self.assertEqual(plan["output"], "all_scored_spread_boxes")
        totals = [0, 0]
        for part in prior.PARTS:
            _, frames, index, records = prior.field.archive(root, part)
            receipt = summary["parts"][part]
            obj = json.loads(prior.maps.checked(folder/(part+".json"), receipt["sha"]))
            self.assertEqual(obj["part"], part)
            self.assertEqual(obj["plan"], summary["plan"])
            self.assertEqual(obj["checksum"], prior.maps.digest(json.dumps(obj["rows"], sort_keys=True).encode()))
            self.assertEqual(len(records), len(frames))
            self.assertEqual(receipt["frames"], len(frames))
            passed = ready = 0
            for frame, row in zip(frames, obj["rows"], strict=True):
                self.assertEqual(row["key"], frame["digest"])
                self.assertEqual(row["refs"], index[frame["digest"]]["refs"])
                if not row["refs"]:
                    self.assertIsNone(row["prediction"])
                    continue
                pred = row["prediction"]
                self.assertEqual(set(pred), {"box", "score"})
                self.assertTrue(all(0 <= c <= 1 for c in pred["box"]))
                ready += 1
                passed += int(pred["score"] >= prior.LIMIT)
            self.assertEqual((ready, passed), (receipt["ready"], receipt["passed"]))
            self.assertLess(passed, ready)
            totals[0] += len(frames)
            totals[1] += ready
        self.assertEqual(totals, [6478, 6447])
