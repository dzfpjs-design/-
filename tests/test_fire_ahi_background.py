"""Synthetic invariants for the offline AHI comparison."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from scripts import fire_ahi_background as bg, fire_ahi_groups as groups


def sample(minute, clear=False):
    stamp = datetime(2020, 1, 1, 15, tzinfo=timezone.utc) + timedelta(minutes=minute)
    image = {(x, y): (290., 288.) for x in range(100, 121) for y in range(100, 121)}
    if not clear:
        for x in range(108, 113):
            for y in range(108, 113):
                image[x, y] = (305., 283.)
    image[110, 110] = (320., 297.)
    return bg.thermal.ThermalSample(
        satellite="Himawari-8", pixel=(110, 110), observed_at=stamp, observed13_at=stamp,
        latitude=-33., longitude=150., uncertainty_m=1400, grid=image)


class Background(unittest.TestCase):
    def test_contextual_recovery_does_not_backdate(self):
        rows = bg.trace([sample(0), sample(10), sample(20)])
        self.assertEqual([r["combined_run"] for r in rows], [False, False, True])
        self.assertTrue(all(r["added"] and not r["base"] for r in rows))
        self.assertGreater(rows[0]["new_radius"], rows[0]["old_radius"])
        self.assertFalse(bg.trace([sample(0), sample(10), sample(30)])[-1]["combined_run"])
        clear = bg.trace([sample(i, True) for i in (0, 10, 20)])[-1]
        self.assertTrue(clear["base_run"] and clear["combined_run"])
        self.assertFalse(clear["added"])

    def test_screened_series_cannot_fill_a_gap_in_the_longwave_channel(self):
        scans = [sample(t) for t in (0,10,20)]
        scans[0] = replace(scans[0],observed13_at=scans[0].observed_at-timedelta(seconds=40))
        scans[1] = replace(scans[1],observed13_at=scans[1].observed_at+timedelta(seconds=40))
        rows = bg.trace(scans)
        self.assertTrue(all(r['added'] for r in rows))
        self.assertFalse(rows[-1]['combined_run'])

    def test_cloud_missing_water_and_fixed_do_not_gain_alert(self):
        for params in (dict(cloud_masked=True), dict(water_masked=True), dict(observed13_at=None)):
            row = bg.trace([replace(sample(0), **params)])[0]
            self.assertFalse(row["added"])
            self.assertIsNone(row["screened"])
        fixed = bg.thermal.FixedHeatSource(-33., 150., 100.)
        row = bg.trace([sample(0)], [fixed])[0]
        self.assertEqual(row["original"], "fixed_source")
        self.assertFalse(row["added"])

    def test_insufficient_background_is_not_positive(self):
        scene = sample(0)
        sparse = {k: v for k, v in scene.grid.items() if all(108 <= n <= 112 for n in k)}
        row = bg.trace([replace(scene, grid=sparse)])[0]
        self.assertEqual(row["screened"], "insufficient_background")
        self.assertFalse(row["added"])

    def test_bridge_can_reduce_object_matches(self):
        known = {(0, 1, 1), (0, 3, 1)}
        result = groups.compare(known, known, known | {(0, 2, 1)})
        self.assertEqual(result["original"]["matched"], 2)
        self.assertEqual(result["expanded"]["matched"], 1)
        self.assertEqual(result["new_components"], 0)
        with self.assertRaises(ValueError):
            groups.compare(known, known, set())

    def test_cross_scan_earlier_and_new_component(self):
        known = {(0, 1, 1), (10, 1, 1), (10, 5, 1)}
        result = groups.compare(known, {(10, 1, 1)}, known)
        self.assertEqual(result["earlier_by_minutes"], [10])
        self.assertEqual(result["newly_touched"], 1)
        self.assertEqual(result["new_components_touching_reference"], 1)

    def test_sealed_predictions_reject_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "predictions.json"
            self.assertEqual(bg.freeze(path, [1]), bg.freeze(path, [1]))
            with self.assertRaises(ValueError):
                bg.freeze(path, [2])
