"""Small synthetic checks. No site credentials or held images."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import numpy as np
    from scripts import fire_region_score as score, fire_region_review as review
    from scripts import fire_region_burden as burden, fire_region_factor as factor
    from scripts.fire_blind_infer import freeze
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL", "torch", "safetensors", "onnx", "onnxruntime"):
        raise
    raise unittest.SkipTest("requires the detector runtime") from exc

BOX = [.1, .2, .2, .3]
SHIFT = [.12, .2, .22, .3]
FAR = [.6, .2, .7, .3]


class ReviewDemand(unittest.TestCase):
    def test_swaps_and_unchanged_total(self):
        stats = score.paired(dict(a=False, b=True), dict(a=True, b=False))
        self.assertEqual((stats["gains"], stats["losses"], stats["retained"]), (1, 1, 0))
        with self.assertRaises(ValueError):
            score.paired(dict(a=True), dict(b=True))
        with self.assertRaises(ValueError):
            score.paired(dict(a=1), dict(a=True))

    def test_existing_boxes_win_and_unknowns_are_not_background(self):
        labels = dict(p=[BOX], n=[], u=None)
        current = dict(p=FAR, n=None, u=None)
        days = [dict(key="one", base=True), dict(key="two", base=False)]
        a = {k: dict(ranked=None) for k in (*labels, "one", "two")}
        b = {k: dict(ranked=BOX) for k in a}
        pairs = score.shifts(labels, current, days, a, b, "ranked")
        self.assertEqual(pairs["marked"]["neither"], 1)
        self.assertEqual((pairs["negative"]["total"], pairs["negative"]["gains"]), (1, 1))
        self.assertEqual((pairs["day"]["retained"], pairs["day"]["gains"]), (1, 1))
        with self.assertRaises(ValueError):
            score.shifts(labels, current, days*2, a, b, "ranked")

    def test_existing_periods_can_merge(self):
        days = [dict(group="site", stamp=t, key=k, base=(k != "bridge"))
                for t, k in ((0, "a"), (300, "bridge"), (600, "b"))]
        answers = {r["key"]: dict(strict=BOX) for r in days}
        burden, extra = score.hist.compare.timeline(days, answers)
        self.assertEqual(burden["existing"]["periods"], 2)
        self.assertEqual(burden["strict"]["periods"], 1)
        self.assertEqual(burden["strict"]["added"], 1)
        self.assertEqual(extra, [])

    def test_revisit_cannot_backdate_a_localization(self):
        rows = [dict(key="a", stamp=500, base=False), dict(key="b", stamp=560, base=False)]
        predictions = dict(a=dict(ranked=BOX), b=dict(ranked=SHIFT))
        ref = {k: dict(strict=None) for k in predictions}
        with patch.object(score.hist.fixed, "comparable_views", return_value=True):
            out = score.pending("same", rows, ref, predictions, lambda r: r)
            self.assertTrue(out[0]["requested"])
            self.assertIsNone(out[0]["box"])
            self.assertEqual((out[1]["box"], out[1]["stamp"]), (SHIFT, 560))
            rows[1]["stamp"] += 1
            self.assertIsNone(score.pending("same", rows, ref, predictions, lambda r: r)[1]["box"])
        ref["a"]["strict"] = FAR
        out = score.pending("same", rows, ref, predictions, lambda r: r)
        self.assertEqual(out[0]["box"], FAR)
        self.assertFalse(out[0]["requested"])

    def test_corrupted_replay_cannot_be_resumed(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            token = freeze(p / "part.json", dict(plan="frozen", rows={}))
            index = freeze(p / "index.json", dict(plan="frozen", blocks={"part.json": token}))
            (p / "part.json").write_bytes(b"{}")
            with patch.object(burden.wide.replay, "inputs", return_value={}), \
                    patch.object(burden, "lock", return_value=({}, {}, p, "frozen")):
                with self.assertRaises(ValueError):
                    burden.decisions(p, p, p, index)
            self.assertFalse((p / "宽幅负担预测.json").exists())


class CaseReview(unittest.TestCase):
    def test_late_save_does_not_rewrite_first_prompt(self):
        a = dict(time=0, square=review.locate(None, [BOX]), wide=review.locate(FAR, [BOX]))
        b = dict(time=60, square=review.locate(BOX, [BOX]), wide=review.locate(BOX, [BOX]))
        self.assertEqual(review.classify([a, b]), "retained")
        self.assertEqual(review.classify([a]), "neither")
        with self.assertRaises(ValueError):
            review.classify([b, a])
        with self.assertRaises(ValueError):
            review.classify([dict(a, time=61)])
        values = review.measures([dict(frames=[a, b])])
        self.assertEqual(values["square"]["first_correct"], 1)
        self.assertEqual(values["wide"]["first_correct"], 0)
        self.assertEqual(values["wide"]["at_limit"], 1)

    def test_gallery_rejects_path_escape_and_verifies_content(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "opened"
            root.mkdir()
            key = sha256(b"test").hexdigest()
            (Path(tmp) / "outside.jpg").write_bytes(b"test")
            (root / "a #1.jpg").write_bytes(b"test")
            self.assertEqual(review.photo(root, root, "a #1.jpg", key), "a%20%231.jpg")
            with self.assertRaises(ValueError):
                review.photo(root, root, "../outside.jpg", key)
            with self.assertRaises(ValueError):
                review.photo(root, root, "a #1.jpg", "0"*64)

    def test_controls_match_both_preprocessing_paths(self):
        image = np.arange(37*53*3, dtype=np.uint8).reshape(37, 53, 3)
        original, shape = factor.wide.prepare(image)
        tensor, size = factor.prepare(image, 1792, False)
        self.assertEqual(size, shape)
        np.testing.assert_array_equal(original, tensor)
        square, size = factor.prepare(image, 1024, True)
        self.assertEqual(size, (1024, 1024))
        expected = factor.cv2.resize(image, size)[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32)/255
        np.testing.assert_array_equal(expected, square)
        reduced, size = factor.prepare(image, 1024, False)
        self.assertEqual(size[0], 1024)
        self.assertLess(size[1], 1024)
        self.assertEqual(reduced.shape[2] % 32, 0)
        with self.assertRaises(ValueError):
            factor.prepare(image, 512, True)
