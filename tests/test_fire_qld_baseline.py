"""Offline safeguards for previous-week calibration. Never download imagery in tests."""
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

GEO = find_spec('shapely') is not None
if GEO:
    from scripts import fire_qld_baseline as baseline


@unittest.skipUnless(GEO, 'Requires the geospatial analysis environment')
class PreviousWeeks(unittest.TestCase):
    def frame(self, days, sw=1, delta=2, **values):
        at = datetime(2023, 11, 28, 4, 7, 7, tzinfo=timezone.utc) - timedelta(days=days)
        return dict(dict(observed_at=at.isoformat(), observed13_at=(at+timedelta(seconds=1)).isoformat(),
                         pixel=[1811, 3482], quality='usable', daylight='day', anomaly=False,
                         excess07_k=sw, excess_delta_k=delta), **values)

    def setUp(self):
        self.current = self.frame(0, sw=5, delta=5)
        self.history = {d:self.frame(d) for d in baseline.DAYS}

    def test_same_cell_median_separates_the_two_local_contrasts(self):
        self.history[7] = self.frame(7, sw=12, delta=9, anomaly=True)
        self.history[14] = self.frame(14, sw=2, delta=0)
        report = baseline.correction(self.current, self.history)
        self.assertEqual(report['normal'], {'excess07_k': 1.5, 'excess_delta_k': 2.0})
        self.assertEqual(report['reference'], 5)
        self.assertEqual(report['corrected'], 3)
        self.assertTrue(self.history[7]['anomaly'])

    def test_both_clocks_light_and_native_pixel_are_required(self):
        for key in baseline.CLOCKS:
            for delta in (60, 61, -61):
                row = self.frame(7)
                row[key] = (datetime.fromisoformat(row[key])+timedelta(seconds=delta)).isoformat()
                self.assertEqual(baseline.comparable(self.current, row, 7), 'ok' if delta==60 else 'clock')
        for change, result in ((dict(quality='possibly_obscured'), 'possibly_obscured'),
                               (dict(daylight='night'), 'different_light'), (dict(pixel=[1811,3483]),'different_pixel'),
                               (dict(observed_at='2023-11-21T04:07:07'), 'clock'), (dict(sw=float('nan')), 'incomplete')):
            self.assertEqual(baseline.comparable(self.current, self.frame(7, **change), 7), result)
        self.assertEqual(baseline.comparable(self.current, self.frame(-7), 7), 'clock')
        self.assertEqual(baseline.comparable(self.current, self.frame(0), 0), 'clock')

    def test_unknown_not_filled_and_wrong_week_not_substituted(self):
        self.history[7] = self.frame(7, quality='suspect')
        self.assertEqual(baseline.correction(self.current, self.history)['reason'], 'paired')
        self.history[28] = self.frame(21)
        comparison = baseline.correction(self.current, self.history)
        self.assertEqual(comparison['reason'], 'insufficient_history')
        self.assertNotIn('corrected', comparison)
        self.assertEqual(baseline.correction(self.frame(0, quality='missing'), self.history),
                         {'reason':'current_unavailable'})
        del self.history[28]
        with self.assertRaises(ValueError):
            baseline.correction(self.current, self.history)

    def test_cutoff_ties_are_never_broken_by_label_or_id(self):
        for order in ('abcd', 'dcba'):
            scores = {k:{'score':dict(a=5, b=1, c=1, d=0)[k]} for k in order}
            self.assertEqual(baseline.top(scores, 'score', 2), ['a'])
            self.assertEqual(set(baseline.top(scores, 'score', 3)), set('abc'))

    def test_unaligned_point_never_receives_credit(self):
        example = dict(comparison=baseline.correction(self.current, self.history))
        rows = dict(a=example, b=example)
        labels = dict(a=dict(light='night', group='PB', eligible=False),
                      b=dict(light='day', group='control', eligible=True))
        result = baseline.compare(rows, labels)
        self.assertEqual(result['paired'], 1)
        self.assertEqual(result['reasons']['PB'], {'time_mismatch':1})
        for method in ('corrected', 'reference'):
            self.assertEqual(result['light']['day']['top']['5'][method]['keys'], ['b'])
            self.assertEqual(result['light']['night']['top']['5'][method]['keys'], [])

    def test_previously_missing_and_modified_bands_are_rejected(self):
        with TemporaryDirectory() as folder:
            root, filename = Path(folder).resolve(), 'band.bz2'
            urls = {filename:'archive'}
            baseline.validate(root, urls, {filename:None})
            p = root/filename
            p.write_bytes(b'band')
            with self.assertRaises(ValueError):
                baseline.validate(root, urls, {filename:None})
            pin = hashlib.sha256(p.read_bytes()).hexdigest()
            (root/(filename+'.source')).write_text(json.dumps(dict(url='archive', sha256=pin, size=4)))
            baseline.validate(root, urls, {filename:pin})
            p.write_bytes(b'bad!')
            with self.assertRaises(ValueError):
                baseline.validate(root, urls, {filename:pin})
