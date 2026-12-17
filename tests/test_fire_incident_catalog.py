"""Offline synthetic cases only. No third-party archives or credentials required."""

from importlib.util import find_spec
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
import zipfile

from scripts.fire_incident_catalog import (
    array_file,
    assign_overlap_groups,
    bounds,
    split_bands,
    targets,
    unpack,
)


class CatalogTest(TestCase):
    def test_exact_name_and_crc_and_size(self):
        data = b"tiff contents" * 100
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("e/one.tif", data)
            info = z.getinfo("e/one.tif")
            row = dict(
                path=info.filename, compressed=info.compress_size, size=info.file_size, crc32=info.CRC
            )
        self.assertEqual(unpack(buf.getvalue(), row, True), data)
        for bad in [dict(path="e/two.tif"), dict(size=1), dict(crc32=0), dict(compressed=1)]:
            with self.assertRaises(ValueError):
                unpack(buf.getvalue(), dict(row, **bad), True)

    def test_must_have_distinct_ordered_days_and_identical_id(self):
        day = dict(product="VIIRS_Day", day="2020-03-11")
        night = dict(product="VIIRS_Night", day="2020-03-12")
        cases = [[day], [night], [day, dict(night, day=day["day"])], [day, night]]
        r = {str(i): dict(id=str(i), members=lst) for i, lst in enumerate(cases)}
        self.assertEqual([x[0] for x in targets(r)], ["3", "3"])

    def test_rejects_wrong_footprint(self):
        args = ((0.005, 0.005, 0), (0, 0, 0, -100, 40, 0), 200, 200)
        self.assertEqual(bounds(dict(lon=-99.5, lat=39.5), *args), [-100, 39, -99, 40])
        with self.assertRaises(ValueError):
            bounds(dict(lon=-101, lat=39.5), *args)

    def test_transitive_overlap_and_date_independence(self):
        rows = [
            dict(id=name, from_day=d, to_day=d, frames=[dict(bounds_wgs84=[x, 0, x + 2, 2])])
            for name, x, d in [("a", 0, "1"), ("c", 3, "1"), ("b", 1.5, "1"), ("d", 1, "2")]
        ]
        assign_overlap_groups(rows)
        self.assertEqual([x["overlap_group"] for x in rows], ["a", "a", "a", "d"])

    @skipUnless(find_spec("numpy"), "numpy needed for pixel workflow")
    def test_day_labels_never_appear_in_features_and_empty_is_unknown(self):
        import numpy as np

        a = np.ones((4, 4, 8), dtype=np.float32)
        a[0, 0, 3] = np.nan
        a[..., 6:] = 42
        x, valid, masks = split_bands(a, "VIIRS_Day")
        self.assertEqual(x.shape, (4, 4, 6))
        self.assertFalse((x == 42).any())
        self.assertFalse(valid[0, 0])
        self.assertTrue((masks == 42).all())
        _, valid, labels = split_bands(np.zeros((4, 4, 2)), "VIIRS_Night")
        self.assertIsNone(labels)
        self.assertFalse(valid.any())
        with self.assertRaises(ValueError):
            split_bands(a[..., :5], "VIIRS_Night")
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            row = array_file(dest, "sample.npy", x)
            self.assertEqual(row, array_file(dest, "sample.npy", x))
            (dest / "sample.npy").write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                array_file(dest, "sample.npy", x)
