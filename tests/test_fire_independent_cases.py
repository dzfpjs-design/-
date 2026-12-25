"""Public retrospective archives only. No model, blind data, or annotation access."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_independent_cases as cases


class IndependentCasesTests(unittest.TestCase):
    def test_reasons_remain_separate(self):
        self.assertEqual(cases.exclusions(None, [True, True]), [])
        self.assertEqual(cases.exclusions('parent', [True, True]), ['complex_member'])
        self.assertEqual(cases.exclusions(None, [False, False]), ['boa_metadata'])
        self.assertEqual(cases.exclusions('parent', [True, False]), ['complex_member', 'boa_metadata'])
        for offsets in ([True], [None, True], [True, 1]):
            with self.assertRaises(ValueError):
                cases.exclusions(None, offsets)

    def test_dates_bracket_and_quarantine_crossing_pairs(self):
        t = datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()
        a, b, c, d = [f'{day}T00:00:00Z' for day in ('2024-12-30', '2024-12-31',
                                                      '2025-01-01', '2025-01-02')]
        self.assertEqual(cases.period(a, t-90000, b), 'earlier')
        self.assertEqual(cases.period(a, t-1, c), 'crosses_cut')
        self.assertEqual(cases.period(c, t+1, d), 'later')
        for before, after in ((c, d), (b, c), (a[:-1], d), (d, b)):
            with self.assertRaises(ValueError):
                cases.period(before, t, after)

    def test_changed_link_or_outside_whole_minute(self):
        row = dict(key=sha256(b'fire:id').hexdigest(), fire_id='fire', irwin='id', start=1, end=120,
                   initial=None, mapped=dict(lat=28, lon=-117))
        point = dict(kind='0', quality=True, satellite='N', t=60)
        event = dict(row, points=[point], sources=['N'], minutes=1)
        cases.match(row, event)
        for change in [dict(irwin='elsewhere'), dict(key='other'), dict(points=[dict(point, t=61)]),
                       dict(points=[dict(point, kind='2')]), dict(points=[dict(point, quality=False)]),
                       dict(minutes=2), dict(sources=[])]:
            with self.assertRaises(ValueError):
                cases.match(row, dict(event, **change))
        for change in (dict(key='x'), dict(mapped=dict(lat=120, lon=-117))):
            with self.assertRaises(ValueError):
                cases.match(dict(row, **change), dict(event, **change))

    def test_pinned_product_calibration_and_origin(self):
        key = 'B16RCV20240327_30m'
        base = cases.perimeter.scene(key)
        product = 'S2B_MSIL2A_20240327T162839_N0510_R083_T16RCV_20240327T212428.SAFE'
        properties = {'s2:product_uri': product, 'datetime': '2024-03-27T16:44:56Z',
                      'proj:epsg': 32616, 'platform': 'sentinel-2b', 'earthsearch:boa_offset_applied': False}
        assets = {name: {'href': base+'/'+band+'.tif', 'proj:transform': [20, 0, 10, 0, -20, 40],
                         'raster:bands': [dict(offset=-.1, scale=.0001)]}
                  for band, name in cases.perimeter.BANDS.items()}
        raw = json.dumps(dict(id=base.split('/')[-1], properties=properties, assets=assets)).encode()
        descriptor = dict(key=key, url=base+'/'+base.split('/')[-1]+'.json', product=product,
                          utc=properties['datetime'], stac_sha256=sha256(raw).hexdigest())
        record = dict(origin=[10, 40], epsg=32616)
        with TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root/'pieces').mkdir()
            dest = root/'pieces'/(key+'.json')
            dest.write_bytes(raw)
            self.assertIs(cases.product(root, record, descriptor, key), False)
            for change in (dict(origin=[20, 40]), dict(epsg=32615)):
                with self.assertRaises(ValueError):
                    cases.product(root, dict(record, **change), descriptor, key)
            dest.write_bytes(raw+b' ')
            with self.assertRaisesRegex(ValueError, 'hash'):
                cases.product(root, record, descriptor, key)

    def test_exterior_ignores_perimeter_buffer_and_repeat_pixels(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('NumPy unavailable')
        data = np.zeros((2, 1, 5, 3), dtype=np.uint16)
        data[:, 0, :, 2] = [[10, 11, 6, 3, 0], [8, 11, 6, 8, 0]]
        result = cases.exterior(data, np.array([[1, 2, 0, 0, 0]], dtype=np.uint8))
        self.assertEqual(result, dict(cloud_or_shadow=1, water=1, snow=0, no_data=1))

    @unittest.skipUnless(os.environ.get('GA_MTBS_ROOT'), 'Private public-source archive unavailable')
    def test_local_replay_with_offline_sources(self):
        root = Path(os.environ['GA_MTBS_ROOT'])
        saved = cases.verified(root/cases.OUTPUT/'independent.json',
                               '7f5be819413969c3ed4ccda4666d3da8bc7bdc2b048d3e8efb36b56fbfd19944')
        with patch('socket.socket.connect', side_effect=AssertionError):
            actual = cases.load(root)
        self.assertEqual(actual, json.loads(saved))
        self.assertEqual(len(set(r['irwin'] for r in actual['events'])), 110)
        self.assertEqual(actual['summary']['with_heat'], 89)
        self.assertEqual(len(actual['excluded']), 6)
        self.assertEqual(actual['summary']['both_exclusions'], 0)
        self.assertIsNone(actual['visible_smoke'])
        self.assertIs(actual['acceptance'], False)
        with self.assertRaisesRegex(ValueError, 'Repeated'):
            cases.summarize(actual['events'], [actual['events'][0]])
