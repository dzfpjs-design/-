from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import fire_pyrolabel as pyro


class TestPyroLabel(unittest.TestCase):
    def test_case_direction_and_camera_clocks(self):
        start = "pyronear2025/data/test/"
        self.assertEqual(pyro.parse(start+"Pyronear_brison_3/pyronear_brison_3_2023_05_19T03_00_08.jpg"),
                         ("pyronear_brison_3", datetime(2023, 5, 19, 3, 0, 8)))
        self.assertEqual(pyro.parse(start+"courmettes-212/force-06_courmettes-212_2024-04-27T09-48-07.jpg"),
                         ("force-06_courmettes-212", datetime(2024, 4, 27, 9, 48, 7)))
        for key in ("courmettes-275/force-06_courmettes-212_2024-04-27T09-48-07.jpg",
                    "gupo-0249/2025-01-26T11-30-12_camera:_gupo-0249_detection:_258.jpg",
                    "pyronear_adf_1340/pyronear_adf_1340_2023_04_04T12_00_01.jpg"):
            self.assertIsNone(pyro.parse(start+key))

    def test_missing_is_distinct_from_empty_and_clock_endpoints_are_inclusive(self):
        names = {}
        base = "pyronear2025/data/train/valbonne-138/"
        for clock, size in (("12-02-01", 30), ("12-02-00", 24), ("12-01-00", 38),
                            ("12-00-32", None), ("12-00-00", 0)):
            stem = "force-06_valbonne-138_2024-02-22T"+clock
            names[base+stem+".jpg"] = SimpleNamespace(file_size=200)
            if size is not None:
                names[base+"labels/"+stem+".txt"] = SimpleNamespace(file_size=size)
        z = SimpleNamespace(NameToInfo=names, getinfo=names.__getitem__)
        group, = pyro.select(z, [])
        self.assertEqual([r["delta"] for r in group["files"]], [-60, 0, 60])
        self.assertEqual(len(group["missing"]), 1)
        self.assertEqual(list(pyro.select(z, ["2024-02-22"])), [])

    def test_label_semantics(self):
        self.assertEqual(pyro.boxes(b"", 1), [])
        for category in (0, 1):
            label = f"{category} 0.5 0.375 0.5 0.25".encode()
            self.assertEqual(pyro.boxes(label, category), [[0.25, 0.25, 0.75, 0.5]])
            with self.assertRaises(ValueError):
                pyro.boxes(label, 1-category)
        for label in (b"0 nan 0.2 0.1 0.1", b"0 0 0.3 0.5 1", b"0 0.2 0.1 0.1", b"  "):
            with self.assertRaises(ValueError):
                pyro.boxes(label, 0)

    def test_cross_listing_flags_name_variants_but_keeps_distinct_headings(self):
        candidate = pyro.token("force-06_courmettes-212_2024-04-27T09-48-07.jpg")
        self.assertEqual(candidate, pyro.token("pyronear_force_06_courmettes-212_2024-04-27t09-48-07.jpg"))
        self.assertNotEqual(candidate, pyro.token("force-06_courmettes-275_2024-04-27T09-48-07.jpg"))

    def test_refuse_unexpected_inventory_before_download(self):
        with tempfile.TemporaryDirectory() as parent:
            with patch.object(pyro, "exclusions", return_value=[]), patch.object(pyro, "download") as fetch:
                with self.assertRaises(ValueError):
                    pyro.freeze(Path(parent), SimpleNamespace(NameToInfo={}), True)
                fetch.assert_not_called()

    def test_prior_pixels_and_bytes_are_enforced_without_calling_detection(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            frame = dict(time="2024-06-18T09:30:12", delta=0, image="a/b/train/frame.jpg", label="f.txt")
            group = dict(files=[frame], group="key", site="cabanelle", view="force-06_x", day="2024-06-18")
            pyro.seal(root/"plan.json", dict(groups=[group]))
            (root/pyro.local_name(frame["image"])).write_bytes(b"image")
            (root/pyro.local_name(frame["label"])).write_bytes(b"1 0.5 0.5 0.25 0.125")
            decoded = SimpleNamespace(shape=(720, 1280, 3), tobytes=lambda: b"pixels")
            with patch("generic_agents.smoke_detector._decode", return_value=decoded):
                inputs, labels = pyro.unpack(root, dict(jpeg=[], pixels=[]))
                self.assertEqual(set(inputs[0]), {"digest", "group", "stamp", "site", "size", "file"})
                self.assertEqual(labels[0]["digest"], inputs[0]["digest"])
                for prior in (dict(jpeg=[pyro.digest(b"image")], pixels=[]),
                              dict(jpeg=[], pixels=[pyro.digest(b"pixels")])):
                    with self.assertRaises(ValueError):
                        pyro.unpack(root, prior)
