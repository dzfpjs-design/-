"""Offline NOAA page integrity, exact scan alignment and retrospective review."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_h09_visibility as masks


ARCHIVE = os.getenv("GA_H09_MASK_CHECK")
SLOT = datetime(2024, 12, 25, 15, 40, tzinfo=timezone.utc)


def sample(index):
    slot = SLOT + timedelta(minutes=10 * index)
    return dict(
        x=2825, y=4600, latitude=-37.339987, longitude=142.44297,
        satellite="Himawari-9", slot=slot.isoformat(), role="polar",
        observed_at=(slot + timedelta(minutes=8, seconds=56)).isoformat(),
        b13_at=(slot + timedelta(minutes=8, seconds=57)).isoformat(),
        daylight="night", quality="usable", anomaly=False,
        cloud=dict(mask="clear", flag=0, probability=.01),
        margins=dict(failed=["bt07"]),
    )


class Alignment(TestCase):
    def test_same_cell_both_bands_and_mask_validity(self):
        row = sample(0)
        values = dict(row=row, start=SLOT + timedelta(seconds=21),
                      end=SLOT + timedelta(seconds=580), lat=row["latitude"],
                      lon=row["longitude"], code=0, quality=0, probability=.1234567)
        for code, label in enumerate(("clear", "probably_clear", "probably_cloudy", "cloudy")):
            result = masks.collocate(**dict(values, code=code))
            self.assertEqual(result, {"mask": label, "flag": 0, "probability": .123457})
        for changes in (
            dict(start=SLOT + timedelta(minutes=1)), dict(end=SLOT + timedelta(seconds=601)),
            dict(row=sample(1)), dict(row=dict(row, observed_at=sample(1)["observed_at"])),
            dict(row=dict(row, b13_at=sample(1)["b13_at"])),
            dict(lat=row["latitude"] + .001), dict(lon=row["longitude"] - .001),
            dict(lat=float("nan")), dict(code=-1), dict(code=4), dict(code=False),
            dict(quality=7), dict(quality=-1), dict(quality=True),
            dict(probability=-.01), dict(probability=1.01), dict(probability=float("nan")),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                masks.collocate(**dict(values, **changes))

    def test_only_the_last_three_eligible_scans_can_trigger_review(self):
        seq = [sample(i) for i in range(3)]
        self.assertFalse(masks.watch(seq[:2]))
        self.assertTrue(masks.watch(seq))
        self.assertTrue(masks.watch([dict(sample(-1), anomaly=True), *seq]))
        for change in (
            dict(daylight="day"), dict(daylight="twilight"), dict(anomaly=True), dict(anomaly=None),
            dict(quality="suspect"), dict(margins=None), dict(margins={"failed": ["bt07", "delta"]}),
            dict(cloud={"mask": "probably_clear", "flag": 0}),
            dict(cloud={"mask": "clear", "flag": 1}),
            dict(satellite="Himawari-8"), dict(x=2824), dict(y=4601),
        ):
            with self.subTest(change=change):
                self.assertFalse(masks.watch([seq[0], dict(seq[1], **change), seq[2]]))
        self.assertFalse(masks.watch([*seq, sample(4)]))
        self.assertFalse(masks.watch(seq[::-1]))
        for clock in ("slot", "observed_at", "b13_at"):
            for seconds, expected in ((-61, False), (-60, True), (60, True), (61, False)):
                last = dict(seq[2])
                last[clock] = (datetime.fromisoformat(last[clock]) + timedelta(seconds=seconds)).isoformat()
                with self.subTest(clock=clock, seconds=seconds):
                    self.assertEqual(masks.watch([*seq[:2], last]), expected)

    def test_no_future_support_and_no_extra_votes_for_multiple_polar_centres(self):
        rows = [sample(i) for i in range(4)]
        rows[-1]["anomaly"] = None
        points = [dict(x=r["x"], y=r["y"], slot=r["slot"]) for r in rows]
        result = masks.classify(rows[::-1], [*points, points[2]])
        self.assertEqual((result["points"], result["matched"]), (5, 4))
        self.assertEqual(result["by_mask"]["clear"],
                         {"no_alert": 3, "unresolved": 1, "additional_review": 1})
        self.assertEqual([r["study_review"] for r in rows], [False, False, True, False])
        self.assertIs(rows[2]["anomaly"], False)
        self.assertEqual(rows[2]["polar_points"], 2)
        for invalid in (rows[1:], [*rows, dict(rows[0])], [dict(rows[0], role="offset"), *rows[1:]]):
            with self.assertRaises(ValueError):
                masks.classify(invalid, points)


class OfflineMask(TestCase):
    key = "202412251540"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.network = self.enterContext(patch("scripts.fire_cloud_sources.urlopen",
                                                side_effect=AssertionError("No network")))
        self.legacy = self.enterContext(patch.object(masks.CloudFile, "_block",
                                                      side_effect=AssertionError("H08 lookup")))
        record = ["test.nc", "test", 4, "0", sha256(b"mask").hexdigest()]
        self.enterContext(patch.dict(masks.PRODUCT, {self.key: record}))
        self.page = self.root / self.key / "0.bin"
        self.page.parent.mkdir()

    def test_refuse_missing_truncated_appended_replaced_or_symlinked_pages(self):
        with self.assertRaises(ValueError):
            masks.Mask(self.root, self.key, False)
        for data in (b"mas", b"mask!", b"MASK"):
            self.page.write_bytes(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                masks.Mask(self.root, self.key, False)
        self.page.unlink()
        other = self.root / "other"
        other.write_bytes(b"mask")
        self.page.symlink_to(other)
        with self.assertRaises(ValueError):
            masks.Mask(self.root, self.key, False)
        self.page.unlink()
        self.page.write_bytes(b"mask")
        with masks.Mask(self.root, self.key, False) as handle:
            self.assertEqual(handle.read(4), b"mask")
            with self.assertRaises(ValueError):
                handle._block(masks.BLOCK)
        self.legacy.assert_not_called()
        self.network.assert_not_called()

    def test_page_lost_during_validation_stays_offline(self):
        self.page.write_bytes(b"mask")
        original = Path.is_file

        def disappear(path):
            present = original(path)
            if present and path == self.page:
                path.unlink()
            return present

        with patch.object(Path, "is_file", disappear), self.assertRaises((ValueError, FileNotFoundError)):
            masks.Mask(self.root, self.key, False)
        self.legacy.assert_not_called()
        self.network.assert_not_called()


@skipUnless(ARCHIVE, "Requires reviewed H09 projection and NOAA CMSK pages")
class ArchivedMasks(TestCase):
    def test_two_days_all_ten_masks_and_exact_polar_matches(self):
        context = Path(ARCHIVE) / "热源对照"
        folder = Path(ARCHIVE) / "云掩膜"
        self.assertEqual(len(masks.PRODUCT), 10)
        for key in masks.PRODUCT:
            self.assertTrue((folder / key).is_dir())
        with TemporaryDirectory() as tmp, patch("scripts.fire_cloud_sources.urlopen",
                                                 side_effect=AssertionError("No network")):
            output = Path(tmp) / "visibility.json"
            pin = masks.evaluate(context, folder, output)
            self.assertEqual(pin, "65087fbbed46c8b1619b0c3769acc6262dc0500e9ee4e707b43fa292a6e22637")
            self.assertEqual(sha256(output.read_bytes()).hexdigest(), pin)
            result = json.loads(output.read_bytes())
        for key in ("acceptance", "field_evidence", "blind"):
            self.assertIs(result[key], False)
        self.assertEqual(set(result["source_products"]), set(masks.PRODUCT))
        night, day = "2024-12-25", "2025-12-16"
        for date, count, points, matched, reviewed in ((night, 684, 662, 86, 3), (day, 160, 116, 25, 0)):
            rows, stats = result["study"][date], result["summary"][date]
            self.assertEqual(len(rows), count)
            self.assertEqual((stats["points"], stats["matched"]), (points, matched))
            self.assertEqual(stats["study_cells"], {"polar": reviewed, "offset": 0})
            self.assertTrue(all(r["cloud"]["flag"] == 0 for r in rows))
            self.assertFalse(any(r["study_review"] and r["polar_points"] for r in rows))
        self.assertEqual(result["summary"][night]["by_mask"]["cloudy"]["alert"], 26)
        self.assertEqual(result["summary"][day]["by_mask"]["clear"]["unresolved"], 1)
        far = [r for r in result["study"][day] if (r["x"], r["y"]) == (1782, 4443)]
        self.assertEqual([r["cloud"]["mask"] for r in far], ["cloudy"] * 4)
