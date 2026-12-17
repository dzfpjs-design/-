"""Offline regressions for selection, masking and immutable exports."""

from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts.fire_perimeter import corners, eligible, get, publish, quality, scene, sha, separated, terrain


class PerimeterTest(TestCase):
    def test_named_same_tile_on_opposite_sides_of_ignition(self):
        row = dict(ig_date=20230504, pre_id="A12RWV20230401_30m", post_id="B12RWV20230505_30m")
        self.assertEqual([row], eligible([row]))
        self.assertTrue(scene(row["pre_id"]).endswith("/12/R/WV/2023/4/S2A_12RWV_20230401_0_L2A"))
        for bad in (
            dict(ig_date=20230505),
            dict(post_id="B12RWX20230505_30m"),
            dict(pre_id="A12RWV20211231_30m"),
            dict(pre_id=None),
            dict(post_id=None),
        ):
            self.assertEqual([], eligible([dict(row, **bad)]))
        with self.assertRaises(ValueError):
            scene("../untrusted")

    def test_20m_window(self):
        self.assertEqual(
            corners(dict(origin=[100000, 5000000], pixel=[100, 50])), (102000, 4988760, 112240, 4999000)
        )

    @skipUnless(find_spec("pyproj"), "Requires pyproj")
    def test_no_spatial_or_identity_reuse(self):
        a = dict(irwinid="a", fire_name="North", pre_id="A12ABC", ig_date=20230302, center=[-114, 30])
        b = dict(irwinid="b", fire_name="West", pre_id="B12XYZ", ig_date=20240302, center=[-114, 32])
        self.assertTrue(separated(b, [a]))
        for override in [
            dict(irwinid="a"),
            dict(ig_date=20230302),
            dict(pre_id="B12ABC"),
            dict(center=[-114, 30.01]),
            dict(fire_name="NORTH"),
        ]:
            self.assertFalse(separated(dict(b, **override), [a]))

    @skipUnless(find_spec("numpy"), "Requires numpy")
    def test_surface_is_valid_in_both_dates_and_excludes_every_other_class(self):
        import numpy as np

        frame = np.ones((1, 12, 3), dtype="uint16")
        frame[0, :, 2] = np.arange(12)
        self.assertEqual(np.flatnonzero(terrain(frame)).tolist(), [4, 5])
        frame[0, 5, 1] = 0
        self.assertEqual(np.flatnonzero(terrain(frame)).tolist(), [4])

    @skipUnless(find_spec("numpy"), "Requires numpy")
    def test_buffer_and_coverage_limits(self):
        import numpy as np

        mask = np.zeros((1, 2504), dtype="uint8")
        mask[0, :2] = 1
        mask[0, 2:4] = 2
        a = np.full((1, 2504, 3), 4, dtype="uint16")
        b = a.copy()
        b[0, 0, 2] = 9
        self.assertTrue(quality(mask, a, b)["coverage_ok"])
        a[0, 1, 2] = 8
        self.assertFalse(quality(mask, a, b)["coverage_ok"])
        a[0, 1, 2] = 4
        a[0, 4, 0] = 0
        result = quality(mask, a, b)
        self.assertEqual(result["clear_far_background"], 2499)
        self.assertFalse(result["coverage_ok"])

    def test_digest_rejects_tampering_and_missing_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            where = root / "manifest.json"
            with self.assertRaises(FileNotFoundError):
                get(root, where, "", cached=True)
            digest = sha(b"[1]")
            publish(where, [1], digest)
            with self.assertRaises(ValueError):
                publish(where, [2], digest)
            where.write_bytes(b"[9]")
            with self.assertRaises(ValueError):
                publish(where, [1], digest)
            self.assertEqual(where.read_bytes(), b"[9]")
