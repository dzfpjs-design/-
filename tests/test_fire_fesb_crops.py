import importlib.util
import json
import os
from pathlib import Path
import unittest

from scripts import fire_fesb as base, fire_fesb_crops as crops


class TestFesbCrops(unittest.TestCase):
    def test_native_crop_maps_back_to_full_frame(self):
        box = crops.project((0, 0, 1, 1), (360, 230, 360, 346))
        self.assertEqual(box, [.5, 230/576, 1., 1.])
        with self.assertRaises(ValueError):
            crops.project((0, 0, 0, 1), (0, 0, 360, 346))

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "需要 NumPy")
    def test_unreencoded_regions(self):
        import numpy as np
        seen = []

        def detect(img):
            seen.append((img.shape, img[0, 0, 0]))
            return .5, (0., 0., 1., 1.)

        image = np.zeros((576, 720, 3), dtype=np.uint8)
        image[230, 360, 0] = 17
        results = crops.infer(image, [(360, 230, 360, 346)], detect)
        self.assertEqual(seen, [((346, 360, 3), 17)])
        self.assertEqual(results, [[.5, [.5, 230/576, 1., 1.]]])

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "需要 NumPy")
    def test_union_counts_a_frame_once_and_keeps_false_responses(self):
        import numpy as np
        mask = np.zeros((10, 10), dtype=bool)
        mask[5, 5] = True
        half = (.5, (.4, .4, .6, .6))
        missed = (.49, None)
        shifted = (.9, (.1, .1, .6, .6))
        preds = [half, half, shifted, missed, missed, missed]
        rows = [
            dict(frame=0, **crops.compare(~np.ones_like(mask), missed, preds)),
            dict(frame=1, **crops.compare(mask, missed, preds)),
            dict(frame=2, **crops.compare(mask, half, preds)),
        ]
        stats = crops.summarize(rows)
        self.assertEqual((stats["full_center_first"], stats["union_center_first"]), (2, 1))
        self.assertEqual((stats["union"], stats["union_center"]), (2, 2))
        self.assertEqual((stats["full_negative"], stats["union_negative"]), (0, 1))
        self.assertEqual((stats["crop_center"], stats["crop_overlap"]), (4, 6))
        self.assertEqual(stats["negative_crop_boxes"], 3)
        with self.assertRaises(ValueError):
            crops.compare(mask, missed, preds[:-1])

    @unittest.skipUnless(os.getenv("GA_FESB_SOURCE") and os.getenv("GA_FESB_RESULT"),
                         "需要私有分割及封存结果")
    def test_pinned_baseline_and_all_crop_predictions(self):
        src = Path(os.environ["GA_FESB_SOURCE"])
        out = Path(os.environ["GA_FESB_RESULT"])
        branch = out / "crops"
        baseline = crops.checked(out/"report.json", crops.BASELINE)
        lock = crops.checked(out/"locked.json", baseline["locked"])
        report = json.loads((branch/"report.json").read_bytes())
        frozen = crops.checked(branch/"locked.json", report["locked"])
        plan = crops.checked(branch/"plan.json", frozen["plan"])
        self.assertEqual(plan["baseline"], crops.BASELINE)
        self.assertEqual(plan["threshold"], .5)
        self.assertEqual(report["cost"]["calls"], 1284)
        self.assertEqual(len(frozen["predictions"]), 214)
        for name in base.ARCHIVES:
            full = crops.checked(out/(name+".json"), lock["predictions"][name])
            values = []
            for (n, raw, bmp), row in zip(base.archive(src, name), full["rows"], strict=True):
                path = branch / f"{name}-{n:04d}.json"
                checkpoint = crops.checked(path, frozen["predictions"][path.name])
                self.assertEqual(row["jpeg"], base.digest(raw))
                self.assertEqual(checkpoint["key"]["frame"], n)
                self.assertEqual(checkpoint["key"]["raw_pixels"], row["raw_pixels"])
                values.append(dict(frame=n, **crops.compare(
                    base.truth(bmp), row["primary"], checkpoint["crops"]
                )))
            summary = report["archives"][name]
            self.assertEqual(crops.checked(branch/(name+".scores.json"), summary["rows"]), values)
            self.assertEqual(dict(**crops.summarize(values), rows=summary["rows"]), summary)
