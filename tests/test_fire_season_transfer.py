"""Clock, partition, cache identity and frozen temporal transfer checks."""
from datetime import datetime, timedelta
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

VISION = all(find_spec(k) for k in ("numpy", "torch", "cv2"))
if VISION:
    import numpy as np
    from scripts import fire_feature_maps as maps, fire_feature_predict as policy
    from scripts import fire_season_transfer as transfer


def source():
    start = datetime(2025, 2, 1, 16)
    rows = [
        dict(file=f"{i}.jpg", sha256=f"d{i}", truth=None, elapsed=dt,
             clock=(start+timedelta(seconds=dt)).isoformat())
        for i, dt in enumerate((0, 30, 150, 270, 330))
    ]
    rows[-1]["history_indices"] = [3, 2, 1]
    return dict(key="west", start=rows[0]["clock"], split="external",
                excluded=[], rows=rows, target_indices=[4], site="hill")


@skipUnless(VISION, "需要 CPU 视觉环境")
class TestSeasonTransfer(TestCase):
    def test_retains_verified_references_instead_of_reselecting(self):
        frames, refs = transfer.sequence(source())
        self.assertEqual([item["refs"] for item in refs], [[], [], [], [], ["d3", "d2", "d1"]])
        self.assertEqual(frames[-1]["stamp"]-frames[0]["stamp"], 330)
        self.assertEqual(frames[0]["size"], [1280, 720])
        self.assertEqual(set(frames[0]), {"digest", "stamp", "size", "site", "file", "group"})

    def test_invalid_references_and_undesignated_targets_are_rejected(self):
        for invalid in ([4, 2, 0], [3, 2, -1], [2, 3, 0], [3, 3, 0], [3, 2], [3, 2, True]):
            sample = source()
            sample["rows"][-1]["history_indices"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                transfer.sequence(sample)
        for key, value in (("target_indices", []), ("excluded", ["bad_background"])):
            with self.assertRaises(ValueError):
                transfer.sequence(dict(source(), **{key: value}))

    def test_foreign_or_reordered_feature_is_rejected(self):
        frames, refs = transfer.sequence(source())
        reference = [dict(record=dict(key=r["key"], recipe="a", sha="unused")) for r in refs]
        frames[3]["group"] = "foreign"
        with self.assertRaisesRegex(ValueError, "Foreign"):
            list(transfer.vectors(None, frames, refs, reference, "a"))
        with self.assertRaisesRegex(ValueError, "Out-of-order"):
            list(transfer.vectors(None, frames, refs, reference[::-1], "a"))

    def test_non_targets_not_counted_as_temporal_exposure(self):
        frames, refs = transfer.sequence(source())
        rows = [dict(**ref, output=None, issue=None, alarm=False, base=None) for ref in refs]
        rows[0]["base"] = [.1, .1, .2, .3]
        rows[-1]["output"] = {"temporal": dict(score=policy.LIMITS["temporal"], spread=rows[0]["base"])}
        totals = transfer.report(frames, rows, {frames[0]["group"]: "external"})
        self.assertIsNone(totals["truth"])
        split = totals["splits"]["external"]
        self.assertEqual((split["ready"], split["baseline"], split["baseline_all"]), (1, 0, 1))
        self.assertEqual((split["combined"], split["additional"]), (1, 1))
        rows[-1]["output"] = None
        with self.assertRaises(ValueError):
            transfer.report(frames, rows, {frames[0]["group"]: "external"})

    def test_no_existing_output_can_be_replaced(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/"checkpoint.json"
            pin = maps.seal(path, {"n": 1})
            with self.assertRaises(ValueError):
                maps.seal(path, {"n": 2})
            self.assertEqual(json.loads(maps.checked(path, pin)), {"n": 1})

    @skipUnless(os.getenv("GA_FIRE_SEASON_EXTERNAL") and os.getenv("GA_FIRE_SEASON_TRANSFER"),
                "需要封存样本与特征")
    def test_actual_cache_and_report(self):
        root = Path(os.environ["GA_FIRE_SEASON_EXTERNAL"])
        dest = Path(os.environ["GA_FIRE_SEASON_TRANSFER"])
        frames, refs, split = transfer.inputs(root)
        baseline = (dest/"reference.json").read_bytes()
        record = json.loads(baseline)
        inputs = json.loads(maps.checked(dest/"inputs.json", record["plan"]))
        self.assertEqual((inputs["frames"], inputs["split"]), (frames, split))
        self.assertEqual(json.loads(maps.checked(dest/"refs.json", inputs["refs"])), refs)
        self.assertEqual((len(frames), sum(bool(r["refs"]) for r in refs)), (597, 264))
        for frame, row in zip(frames, record["rows"], strict=True):
            rec = row["record"]
            self.assertEqual(rec["key"], frame["digest"])
            self.assertEqual(rec["recipe"], record["plan"])
            path = dest/"cache"/(frame["digest"]+".npy")
            self.assertEqual(json.loads(path.with_suffix(".json").read_bytes()), rec)
            maps.checked(path, rec["sha"])
            arr = np.load(path, mmap_mode="r", allow_pickle=False)
            self.assertEqual(arr.shape, (21, 33600))
            self.assertEqual(arr.dtype, np.float16)
        report = json.loads((dest/"report.json").read_bytes())
        pred = json.loads(maps.checked(dest/"predictions.json", report["predictions"]))
        self.assertEqual(pred["source"], maps.digest(baseline))
        self.assertEqual(pred["weights"], policy.WEIGHTS)
        self.assertEqual(pred["limits"], policy.LIMITS)
        self.assertEqual([r["refs"] for r in pred["rows"]], [r["refs"] for r in refs])
        self.assertEqual(dict(predictions=report["predictions"],
                              **transfer.report(frames, pred["rows"], split)), report)
