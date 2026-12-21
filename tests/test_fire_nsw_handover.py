"""Offline H08 checks. Set GA_FIRE_NSW to include the private archived replay."""
from datetime import timedelta
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless

if find_spec('shapely'):
    from scripts import fire_nsw_handover as h

ROOT = os.getenv('GA_FIRE_NSW')
RESULTS = '3f8d82d4f5f3652206639b83f9994a0c3889b86948b163910ee2a7a01fddf71c'


@skipUnless(find_spec('shapely'), 'NSW boundary checks require Shapely')
class HandoverTests(TestCase):
    def test_only_missing_in_half_open_interval(self):
        for stamp, status, expected in (
            (h.START - timedelta(minutes=10), 'missing', False), (h.START, 'missing', True),
            (h.START, 'invalid', False), (h.START, 'possibly_obscured', False),
            (h.END - timedelta(minutes=10), 'missing', True), (h.END, 'missing', False),
        ):
            self.assertIs(h.selected(dict(slot=stamp.isoformat(), quality=status)), expected)

    def test_only_same_and_preceding_slots_both_bands(self):
        slot = (h.START + timedelta(minutes=10)).isoformat()
        job = ({}, (slot, (-37.7, 149.6)))
        urls = h.requests([job, job])
        expected = {}
        for at in ('1300', '1310'):
            for band in ('07', '13'):
                name = f'HS_H08_20251012_{at}_B{band}_FLDK_R20_S0910.DAT.bz2'
                expected[name] = ('https://noaa-himawari8.s3.amazonaws.com/'
                                  f'AHI-L1b-FLDK/2025/10/12/{at}/{name}')
        self.assertEqual(urls, expected)
        with self.assertRaises(ValueError):
            h.band_file(h.END, 7, 8)

    def test_missing_and_late_second_band_never_become_negatives(self):
        row = dict(polar=h.START.isoformat(), key='original')
        def observation(dt):
            at = (h.START+timedelta(seconds=dt)).isoformat()
            return dict(observed_at=at, observed13_at=at, quality='usable', daylight='night',
                        bt07_k=312., bt13_k=295., delta_k=17., pixel=[3101, 4520], anomaly=False,
                        excess07_k=4., excess_delta_k=3., background_count=12)
        old = observation(-600)
        result = h.outcome(row, observation(0), old)
        self.assertTrue(result['eligible'] and result['paired'] and result['repeat'])
        self.assertFalse(result['primary'])
        missing = h.frame(None, {h.band_file(h.START,b,9)[0]:None for b in (7,13)},
                          h.START, (-37.7,149.6))
        self.assertIn('error', missing)
        late = observation(360) | dict(observed13_at=observation(361)['observed_at'])
        for now, quality in ((missing,'missing'), (late,'time_mismatch')):
            result = h.outcome(row, now, old)
            self.assertEqual(result['quality'], quality)
            self.assertEqual(result['key'], 'original')
            self.assertFalse(result['eligible'] or result['paired'])
            self.assertTrue(all(result[k] is None for k in h.study.RULES))

    @skipUnless(ROOT, 'Optional private archive')
    def test_actual_source_pins_native_grid_identity_and_decisions(self):
        root = Path(ROOT)
        path = root/'handover'
        result = h.verified_json(path/'results.json', RESULTS)
        jobs = h.plan(root)
        pins = h.checked(path, h.requests(jobs))
        self.assertEqual((len(pins), sum(v is None for v in pins.values())), (66, 10))
        self.assertFalse(result['acceptance'] or result['field_evidence'])
        seen = set()
        for (original, (stamp, point)), row in zip(jobs, result['outcomes'], strict=True):
            for k in ('key','tag','event','slot','polar'):
                self.assertEqual(original[k], row[k])
            self.assertEqual(original['quality'], 'missing')
            self.assertEqual(row['satellite'], 'Himawari-8')
            for which, offset in [('current',0), ('previous',-10)]:
                frame = row[which]
                at = h.datetime.fromisoformat(stamp) + timedelta(minutes=offset)
                segment = h.fire_hsd.segment_number(*point)
                names = [h.band_file(at, band, segment)[0] for band in (7,13)]
                if not all(pins[n] for n in names):
                    self.assertEqual(frame['quality'], 'missing')
                    self.assertIn('error', frame)
                    self.assertNotIn('grid', frame)
                    continue
                data = [(path/n).read_bytes() for n in names]
                if not seen:
                    with self.assertRaises(h.fire_hsd.HSDValidationError):
                        h.fire_hsd.thermal_sample(*data, at, 'Himawari-9', *point)
                sample = h.fire_hsd.thermal_sample(*data, at, 'Himawari-8', *point)
                seen.add((at,sample.pixel))
                self.assertEqual(frame['observed_at'], sample.observed_at.isoformat())
                self.assertEqual(frame['observed13_at'], sample.observed13_at.isoformat())
                self.assertEqual(frame['pixel'], list(sample.pixel))
                self.assertEqual(len(frame['grid']), 441)
                for i, cell in enumerate(frame['grid']):
                    x, y = sample.pixel
                    pair = sample.grid.get((x+i%21-10,y+i//21-10))
                    self.assertEqual(cell, [round(t*100) for t in pair] if pair else None)
            current, previous = row['current'], row['previous']
            ok = h.study.eligible(current) and h.study.aligned(row['polar'], current)
            self.assertEqual(row['eligible'], ok)
            answers = h.study.screen(current, previous) if ok else dict.fromkeys(h.study.RULES)
            self.assertEqual({k:row[k] for k in answers}, answers)
        self.assertTrue(seen)
