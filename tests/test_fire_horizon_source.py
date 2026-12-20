"""Synthetic source isolation checks without archives, weights or network calls."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    import numpy as np
    from PIL import Image
    from scripts import fire_horizon_data as data, fire_horizon_source as source
except ModuleNotFoundError as exc:
    if exc.name not in {
        "torch",
        "safetensors",
        "onnxruntime",
        "cv2",
        "numpy",
        "PIL",
        "scipy",
        "av",
    }:
        raise
    raise unittest.SkipTest("requires offline vision packages") from exc


def synthetic_jpeg(optimize):
    rows, columns = np.indices((400, 512))
    pixels = np.stack((rows, columns, rows + columns), axis=-1).astype(np.uint8)
    output = BytesIO()
    Image.fromarray(pixels).save(output, "JPEG", quality=90, optimize=optimize)
    return source.fingerprint(output.getvalue())


class HorizonIsolation(unittest.TestCase):
    def test_site_aliases_hold_across_towers_and_partners(self):
        blocked = {source.station("North-Ridge-01_07")}
        self.assertEqual(blocked, {"north-ridge"})
        self.assertEqual(source.station("Peumo18-014"), "peumo18")
        row = dict(
            camera="NORTH-RIDGE_02-003",
            partner="other",
            date="2020-04-17T11-30-00",
            shard="train-00000-of-00003",
        )
        self.assertFalse(source.permitted(row, blocked, set()))
        self.assertFalse(source.permitted(row, set(), {"2020-04-17"}))
        self.assertFalse(
            source.permitted(dict(row, shard="val-00000-of-00001"), set(), set())
        )
        self.assertTrue(
            source.permitted(
                dict(row, camera="south-ridge-01"), blocked, {"2020-04-18"}
            )
        )

    def test_full_date_excluded_when_any_calibration_site_has_a_capture(self):
        a, b = sorted(data.CALIBRATION)
        valid = [dict(site=a, day="d1"), dict(site=b, day="d2")]
        collision = [dict(site="hill", day="d1"), dict(site="valley", day="d2")]
        clean = [dict(site="hill", day="d3"), dict(site="valley", day="d3")]
        result = data.partition(
            [collision[0], valid[0], clean[0], valid[1], collision[1], clean[1]]
        )
        self.assertEqual(result, {"valid": valid, "train": clean})

    def test_reencoding_same_pixels_is_not_new_data(self):
        first, second = synthetic_jpeg(False), synthetic_jpeg(True)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertTrue(source.repeated(second, [first]))
        # Isolate the decoded-pixel rule from both approximate checks.
        changed = (*second[:2], first[2] ^ 0xFFFF, first[3] + 40)
        self.assertTrue(source.repeated(changed, [first]))

    def test_both_visual_similarity_limits_are_inclusive(self):
        image = np.full((32, 32), 100, dtype=np.float32)
        prior = [("first", "rgb1", 0, image)]
        self.assertTrue(source.repeated(("second", "rgb2", 255, image + 5), prior))
        self.assertFalse(source.repeated(("second", "rgb2", 511, image + 5), prior))
        self.assertFalse(source.repeated(("second", "rgb2", 255, image + 6), prior))
        self.assertTrue(source.repeated(("first", "different", 511, image + 6), prior))


class HorizonLabels(unittest.TestCase):
    def load_one(self, *, annotations="", blank=True, name="frame.jpg", **tag_changes):
        ref = dict(
            image_name="frame.jpg",
            partner="example",
            camera="ridge-2",
            date="2020-01-01T09-30-00",
        )
        tag = dict(ref, annotations=annotations, **tag_changes)
        item = dict(ref, blank=blank, shard="train-00000-of-00003", row=0, part=0)
        fake = Mock(COLUMNS=source.source.COLUMNS)
        batch = Mock()
        batch.read_row_group.return_value.to_pylist.return_value = [tag]
        fake.shard.return_value = (batch, SimpleNamespace(fields=[]))
        fake.bounds.return_value = (0, 1)
        fake.piece.return_value = b"x"
        fake.images.return_value = [dict(path=name, bytes=b"synthetic")]
        with TemporaryDirectory() as folder, patch.object(source, "source", fake):
            ((entry, boxes, raw),) = source.groups(Path(folder), Path(folder), [item])
        self.assertEqual(entry, item)
        self.assertEqual(raw, b"synthetic")
        return boxes

    def test_annotations_and_image_are_joined_at_the_same_source_row(self):
        self.assertEqual(self.load_one(), [])
        self.assertEqual(
            self.load_one(annotations="0 .5 .5 .5 .5", blank=False),
            [[0.25, 0.25, 0.75, 0.75]],
        )
        for change in (
            dict(camera="ridge-3"),
            dict(partner="other"),
            dict(name="wrong.jpg"),
            dict(date="2020-03-24T11-00-00"),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load_one(**change)

    def test_invalid_or_contradictory_labels_cannot_become_background(self):
        with self.assertRaises(ValueError):
            self.load_one(annotations="0 .5 .5 .5 .5", blank=True)
        for bad in (
            "",
            "1 .5 .5 .5 .5",
            "0 .5 .5 0 .5",
            "0 nan .2 .2 .2",
            "0 .05 .5 .7 .8",
        ):
            with self.subTest(label=bad), self.assertRaises(ValueError):
                self.load_one(annotations=bad, blank=False)

    def test_training_supplement_rejects_acceptance_and_field_manifests(self):
        manifest = b'{"plan":"synthetic","rows":[]}'
        for invalid in (
            b'{"training_only":true,"field_evidence":false,"acceptance":true}',
            b'{"training_only":true,"field_evidence":true,"acceptance":false}',
            b'{"training_only":false,"field_evidence":false,"acceptance":false}',
        ):
            with (
                self.subTest(plan=invalid),
                patch.object(data, "read", side_effect=[manifest, invalid]),
                self.assertRaises(ValueError),
            ):
                data.supplement(Path("synthetic"))
