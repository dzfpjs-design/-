import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import fire_fesb as fesb


class TestFesb(unittest.TestCase):
    def test_seal_allows_retry_not_overwrite(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root) / "scores.json"
            first = fesb.seal(p, {"b": 2, "a": 1})
            self.assertEqual(first, fesb.seal(p, {"a": 1, "b": 2}))
            with self.assertRaisesRegex(ValueError, "封存结果不一致"):
                fesb.seal(p, {"a": 0})
            self.assertEqual(fesb.digest(p.read_bytes()), first)

    def test_invalid_zip_is_rejected_before_read(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "Smoke4.zip").write_bytes(b"PK")
            with self.assertRaisesRegex(ValueError, "压缩包校验失败"):
                list(fesb.archive(Path(root), "Smoke4"))

    def test_score_refuses_shifted_or_missing_mask(self):
        row = dict(frame=7, jpeg=fesb.digest(b"jpg"), bmp=fesb.digest(b"bmp"))
        with patch.object(fesb, "archive", return_value=[(6, b"jpg", b"bmp")]):
            with self.assertRaisesRegex(ValueError, "错位"):
                fesb.score(None, "NoSmoke1", [row])
            with self.assertRaises(ValueError):
                fesb.score(None, "NoSmoke1", [])

    def test_archive_numbers_and_unmarked_gaps_are_preserved(self):
        def row(frame, marked, response, overlap, center):
            return dict(frame=frame, pixels=marked, primary=dict(
                response=response, overlap=overlap, center=center, area=1
            ))
        rows = [row(6, 0, True, 0, False), row(7, 1, False, 1, True),
                row(8, 1, True, 1, False), row(9, 0, True, 0, False),
                row(10, 1, True, 1, True)]
        stats = fesb.summarize(rows, "primary")
        self.assertEqual(stats["marked_responses"], 2)
        self.assertEqual(stats["first_marked_response"], 8)
        self.assertFalse(stats["first_marked_frame_hit"])
        self.assertEqual(stats["unmarked_responses"], 2)
        self.assertEqual(stats["marked_center"], 1)
        self.assertEqual(stats["first_marked_center"], 10)
        self.assertEqual(stats["marked_overlap"], 2)
        self.assertIsNone(fesb.summarize(rows[:1], "primary")["first_marked_frame_hit"])

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "需要 NumPy")
    def test_center_overlap_and_exact_threshold(self):
        import numpy as np
        mask = np.zeros((10, 10), dtype=bool)
        mask[-1, -1] = True
        corner = fesb.locate(mask, .5, [.9, .9, 1, 1])
        self.assertEqual(corner, dict(response=True, overlap=1, center=True, area=1))
        full = fesb.locate(mask, .49, [0, 0, 1, 1])
        self.assertEqual(full, dict(response=False, overlap=1, center=False, area=100))
        self.assertFalse(fesb.locate(mask, .9, None)["center"])
        with self.assertRaises(ValueError):
            fesb.locate(mask, .6, [0, 1, 1, .9])
        with self.assertRaises(ValueError):
            fesb.locate(mask, float("nan"), None)

    @unittest.skipUnless(importlib.util.find_spec("cv2"), "需要 OpenCV")
    def test_only_black_label_pixels_are_smoke(self):
        import cv2
        import numpy as np
        labels = np.full(fesb.SHAPE, 255, np.uint8)
        labels[2, 3], labels[10, 1] = 0, 1
        ok, data = cv2.imencode(".bmp", labels)
        self.assertTrue(ok)
        mask = fesb.truth(data.tobytes())
        self.assertEqual(int(mask.sum()), 1)
        self.assertTrue(mask[2, 3])
        with self.assertRaises(ValueError):
            fesb.truth(b"image had no label")

    @unittest.skipUnless(os.getenv("GA_FESB_SOURCE") and os.getenv("GA_FESB_RESULT"),
                         "需要私有分割及封存结果")
    def test_all_real_pairs_reproduce_metrics_without_inference(self):
        src = Path(os.environ["GA_FESB_SOURCE"])
        out = Path(os.environ["GA_FESB_RESULT"])
        summary = json.loads((out / "report.json").read_bytes())
        self.assertEqual(summary["locked"], fesb.digest((out / "locked.json").read_bytes()))
        lock = json.loads((out / "locked.json").read_bytes())
        self.assertEqual(lock["plan"], fesb.digest((out / "plan.json").read_bytes()))
        for name, (_, frames, _, _) in fesb.ARCHIVES.items():
            raw = (out / (name + ".json")).read_bytes()
            self.assertEqual(lock["predictions"][name], fesb.digest(raw))
            result = fesb.score(src, name, json.loads(raw)["rows"])
            self.assertEqual(result["frames"], frames)
            scores = (out / (name + ".scores.json")).read_bytes()
            self.assertEqual(json.loads(scores), result.pop("rows"))
            result["scores_sha256"] = fesb.digest(scores)
            self.assertEqual(result, summary["archives"][name])
