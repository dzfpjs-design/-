"""Independent controls for the development-only overpass diagnostic."""
from datetime import timedelta
from importlib.util import find_spec
import unittest

GEO = find_spec('shapely') is not None
if GEO:
    from shapely.geometry import box
    from scripts import fire_qld_pass as study


@unittest.skipUnless(GEO, 'Needs the geospatial analysis environment')
class PassTests(unittest.TestCase):
    stamp = '2023-02-01T01:00:00+00:00'

    def test_line_order_uses_the_whole_minute_and_both_bands(self):
        for delays in ((-1., 0.), (0., 59.), (59., 61.), (-1., 61.)):
            self.assertEqual(study.clock_relation(delays), 'unresolved')
        self.assertEqual(study.clock_relation((60., 61.)), 'after')
        self.assertEqual(study.clock_relation((-1., -.1)), 'before')
        self.assertEqual(study.clock_relation(None), 'unavailable')
        with self.assertRaises(ValueError):
            study.clock_relation((float('nan'), 0))

    def test_minute_platform_confidence_and_boundary(self):
        t = study.development(self.stamp)
        base = '-22,145,330,1,1,2023-02-01,100,N,VIIRS,n,1,310,5,D,0'.split(',')
        rows = [study.polar.tas.nsw.FIELDS, base]
        for index, value in [(6, '101'), (7, 'J1'), (8, 'MODIS'), (9, 'l'), (14, '2'),
                             (1, '146'), (1, '145.000001'), (1, '145.2')]:
            row = base.copy()
            row[index] = value
            row[12] = '100'
            rows.append(row)
        points = study.points(iter(rows), {t})[t]
        self.assertEqual([r['line'] for r in points], [2, 8, 9, 10])
        pixel = study.hsd._pixel(-22, 145)
        slot = study.polar.slot_for(t, pixel[1])
        key = study.digest(f'{slot.isoformat()}/{pixel[0]}/{pixel[1]}'.encode())
        props = dict(type='WF', ignitiondate=int((t-timedelta(days=1)).timestamp()*1000),
                     outdate=int((t+timedelta(days=1)).timestamp()*1000))
        item = dict(polar=self.stamp, slot=slot.isoformat(), group='WF')
        boundary = props, box(144, -23, 146, -21)
        cells = study.locate(key, item, boundary, points)
        self.assertEqual(len(cells), 2)
        self.assertEqual([r['line'] for r in cells[pixel]], [2, 9])
        with self.assertRaises(ValueError):
            study.locate(key, item, boundary, points[::-1])

    def test_development_only_and_segment_limited(self):
        for stamp in ['2024-01-01T00:00:00+00:00', '2025-01-01T00:00:00+00:00',
                      '2023-02-01T00:00:01+00:00', '2023-02-01T00:00:00+01:00']:
            with self.assertRaises(ValueError):
                study.development(stamp)
        self.assertTrue(study.in_window((2500, 3600), (2490, 3610)))
        self.assertFalse(study.in_window((2500, 3600), (2489, 3610)))
        self.assertFalse(study.in_window((2500, 3850), (2500, 3851)))

    def test_both_actual_clocks_must_fit_the_original_minute(self):
        t = study.development(self.stamp)
        row = dict(quality='usable', daylight='day', anomaly=True, background_count=24, bt07_k=330,
                   bt13_k=304, delta_k=26, excess07_k=25, excess_delta_k=21,
                   observed_at=(t+timedelta(seconds=359)).isoformat(),
                   observed13_at=(t+timedelta(seconds=360)).isoformat())
        self.assertIs(study.observation(self.stamp, row)['primary'], True)
        for k in ('observed_at', 'observed13_at'):
            for stamp in (None, (t+timedelta(seconds=360.1)).isoformat()):
                result = study.observation(self.stamp, {**row, k: stamp})
                self.assertIsNone(result['primary'])

    def test_multiple_positives_do_not_replace_original_unknown_or_double_count(self):
        def cell(frp, primary):
            return dict(points=[dict(frp_mw=frp)], sum_frp_mw=frp, score=dict(primary=primary))
        record = dict(original=dict(primary=None),
                      cells=[cell(5, None), cell(4, True), cell(8, True), cell(6, None)])
        self.assertEqual(study.frp_ranges([record]), dict(first_median_mw=5, max_point_gain_mw=3,
                                                          max_cell_gain_mw=3))
        result = study.summary([record])
        self.assertEqual((result['unknown_with_other_hit'], result['extra_positive']), (1, 2))
        self.assertEqual((result['original_unknown'], result['extra_unknown']), (1, 1))
        self.assertEqual((result['missed_with_other_hit'], result['original_positive']), (0, 0))
        self.assertEqual((result['stronger_point'], result['stronger_other_pixel']), (1, 1))
