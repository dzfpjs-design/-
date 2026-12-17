from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import fire_sequence_source as seq


class TestSequenceSource(unittest.TestCase):
    def test_empty_sidecars_and_inclusive_sixty_seconds(self):
        start = datetime(2025, 1, 30, 20, 14, 15)
        entries = [((start + timedelta(seconds=d)).isoformat(), size)
                   for d, size in [(0, 0), (7, 0), (21, 38), (81, 38), (82, 38)]]
        key = start.strftime("%Y-%m-%dT%H-%M-%S")
        self.assertEqual(seq.window(entries, key), [-21, -14, 0, 60])
        for invalid in (entries[1:], entries[::-1], [entries[0]] + entries,
                        [(name, 0) for name, _ in entries], [(name, 1) for name, _ in entries]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                seq.window(invalid, key)

    def test_classes_empty_multiple_boxes_and_normalized_axes(self):
        self.assertEqual(seq.yolo(b"", 1), [])
        self.assertEqual(seq.yolo(b"1 .5 .25 .25 .5", 1), [[.375, 0., .625, .5]])
        self.assertEqual(len(seq.yolo(b"0 .5 .25 .25 .5\n0 .5 .75 .25 .5\n", 0)), 2)
        for raw in (b"0 .5 .5 .5 .5", b"1 .5 .5", b"1 .5 nan .5 .5",
                    b"1 .5 .5 0 .5", b"1 0 .5 .1 .2", b" "):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                seq.yolo(raw, 1)

    def test_modified_index_fails_before_reading_referenced_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"files.json"
            path.write_bytes(b'{"groups":[]}')
            with self.assertRaisesRegex(ValueError, "校验失败"):
                seq.checked(path, seq.PINS["files.json"])

    @unittest.skipUnless(os.getenv("GA_FIRE_SEQUENCE_SOURCE"), "需要私有逐帧原图")
    def test_originals_labels_and_history(self):
        from scripts.fire_external import annotation
        root = Path(os.environ["GA_FIRE_SEQUENCE_SOURCE"])
        sealed = seq.verify(root)
        self.assertEqual(json.loads((root/"manifest.json").read_bytes()), json.loads(json.dumps(sealed)))
        self.assertFalse(sealed["training"] or sealed["field_evidence"] or sealed["acceptance_eligible"])
        groups = sealed["groups"]
        rows = [row for group in groups for row in group["rows"]]
        self.assertEqual(len(rows), 70)
        self.assertEqual(len(set(r["pixels_sha256"] for r in rows)), 70)
        self.assertTrue(all(row["smoke_truth"] is None for row in rows))
        self.assertEqual(sum(row["marked"] for row in rows), 35)
        self.assertEqual(sum(len(row["boxes_xyxy"]) for row in rows), 36)
        self.assertEqual(sum(all(g["history_offsets"]) for g in groups), 2)
        france = [g for g in groups if g.get("partner")]
        self.assertEqual([len(g["rows"]) for g in france], [16, 22])
        for group in france:
            self.assertTrue(all(group["history_offsets"]))
            for row in group["rows"]:
                self.assertTrue(row["matched_background"])
                self.assertEqual(row["boxes_xyxy"], annotation((root/row["label_file"]).read_text()))
