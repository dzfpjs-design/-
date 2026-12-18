import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import fire_season_external as season


class TestExternalSeason(unittest.TestCase):
    def test_source_time_heading_and_archives_are_not_mixed(self):
        ptz = "pyronear2025/data/train/ptz_peumo5-01/330_fp/0_2025-04-13T18_02_46.jpg"
        self.assertEqual(season.key_and_time(ptz), (
            "ptz_peumo5-01/330_fp/0", "2025-04-13T18:02:46"
        ))
        self.assertNotEqual(season.key_and_time(ptz), season.key_and_time(ptz.replace("/0_", "/90_")))
        self.assertIsNone(season.key_and_time(ptz.replace("_fp/", "/")))
        fr = "pyronear2025/data/train/brison-110/sdis-07_brison-110_2024-03-06T09-30-59.jpg"
        self.assertEqual(season.key_and_time(fr), ("sdis-07_brison-110", "2024-03-06T09:30:59"))

    def test_references_must_be_older_in_separate_bands_and_visually_aligned(self):
        times = [0, 60, 120, 180, 240, 300]
        histories = season.histories(times, lambda i, j: True)
        self.assertEqual(histories, {5: [4, 2, 0]})
        self.assertEqual(season.histories(times, lambda i, j: j != 4)[5], [3, 2, 0])
        self.assertEqual(season.histories(times, lambda i, j: j != 0), {})
        for series in ([], [1, 81], [0, 0], [0, 121, 90], [0, 123]):
            with self.subTest(series=series), self.assertRaises(ValueError):
                season.histories(series, lambda i, j: True)

    def test_corrupt_member_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"label.txt"
            path.write_bytes(b"0 .1 .1 .2 .2")
            with self.assertRaises(ValueError):
                season.checked(path, season.digest(b""))

    @unittest.skipUnless(os.getenv("GA_FIRE_SEASON_EXTERNAL"), "需要私有原始空标签档案")
    def test_actual_holdout_and_development_remain_separate(self):
        root = Path(os.environ["GA_FIRE_SEASON_EXTERNAL"])
        data = season.evaluate(root)
        self.assertEqual(data, json.loads((root/"manifest.json").read_bytes()))
        self.assertFalse(data["verified_negative"] or data["field_evidence"] or data["models_run"])
        self.assertEqual(len(data["groups"]) + len(data["excluded"]), 37)
        self.assertTrue(all(g["excluded"] for g in data["excluded"]))
        inventory = json.loads((root/"plan.json").read_bytes())
        self.assertEqual(inventory["size"], 84992101)
        notes = season.visual_notes(root)
        self.assertEqual(len(notes["groups"]), 37)
        self.assertFalse(notes["alters_split"])
        self.assertTrue(all(g["truth"] is None for g in notes["groups"]))
        self.assertEqual(notes, json.loads((root/"visual_notes.json").read_bytes()))
        self.assertLess(inventory["size"], season.CAP)
        seen = set()
        dev, external = set(), set()
        for g in data["groups"]:
            self.assertFalse(g["excluded"])
            split = g["split"]
            (dev if split == "development" else external).add(g["site"])
            self.assertGreaterEqual(g["span"], 480 if split == "development" else 241)
            self.assertIn(len(g["rows"])-1, g["target_indices"])
            for row in g["rows"]:
                self.assertIsNone(row["truth"])
                self.assertNotIn(row["pixels_sha256"], seen)
                seen.add(row["pixels_sha256"])
                self.assertEqual((root/row["label"]).read_bytes(), b"")
                if "history_indices" in row:
                    for index, (lo, hi) in zip(row["history_indices"], season.BANDS, strict=True):
                        gap = row["elapsed"]-g["rows"][index]["elapsed"]
                        self.assertTrue(lo <= gap <= hi)
        self.assertTrue(dev and external and dev.isdisjoint(external))
