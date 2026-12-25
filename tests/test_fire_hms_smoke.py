"""Offline checks of archived smoke context, independent of the blind camera corpus."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from scripts import fire_hms_smoke as hms


class ArchiveTests(unittest.TestCase):
    def test_julian_minute_is_unambiguous_utc(self):
        self.assertEqual(hms.minute('2024366 2359') + 60, hms.minute('2025001 0000'))
        for text in ('2023366 0000', '2023000 0010', '2023010 2400', '2023010 080', '2023123 0821Z'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                hms.minute(text)

    def test_corruption_never_causes_silent_refresh(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = folder / 'hms_smoke2024.zip'
            path.write_bytes(b'not the pinned archive')
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                hms.source(folder, 2024, fetch=True)
            self.assertEqual(path.read_bytes(), b'not the pinned archive')

    def test_outline_filtering_and_projection(self):
        try:
            import shapefile
            from pyproj import CRS
            from shapely.geometry import Polygon  # noqa: F401
        except ImportError:
            self.skipTest('Requires pyshp, pyproj and shapely')
        streams = {name: BytesIO() for name in ('shp', 'shx', 'dbf')}
        square = [(0, 0), (0, 1), (1, 1), (1, 0), (0, 0)]
        bowtie = [(0, 0), (1, 1), (1, 0), (0, 1), (0, 0)]
        wrapped = [(-179, 0), (-179, 1), (179, 1), (179, 0), (-179, 0)]
        with shapefile.Writer(shapeType=shapefile.POLYGON, **streams) as writer:
            for field in ('Start', 'End', 'Satellite', 'Density'):
                writer.field(field, 'C', size=16)
            for satellite, ring in [('GOES-EAST', bowtie), ('GOES-WEST', wrapped),
                                    ('MODIS', square), ('GOES-EAST', square)]:
                writer.poly([ring])
                writer.record('2024366 2359', '2025001 0001', satellite, 'Light')

        def bundle(epsg):
            data = BytesIO()
            with ZipFile(data, 'w') as archive:
                for name, stream in streams.items():
                    archive.writestr('hms_smoke2024.' + name, stream.getvalue())
                archive.writestr('hms_smoke2024.prj', CRS.from_epsg(epsg).to_wkt())
            return data.getvalue()

        records, dates, counts = hms.parse(bundle(4326), 2024)
        self.assertEqual(counts, dict(total=4, goes=1, non_goes=1, geometry_excluded=2))
        self.assertEqual([o.index for o in records], ['2024-3'])
        self.assertEqual(dates, {hms.minute('2024366 2359') // hms.DAY})
        with self.assertRaises(ValueError):
            hms.parse(bundle(3857), 2024)


class SmokeContextTests(unittest.TestCase):
    def setUp(self):
        try:
            from shapely.geometry import Point, box
        except ImportError:
            self.skipTest('Requires shapely')
        self.box = box
        self.shape = box(-120, 32, -118, 34)
        self.point = Point(-119, 33)
        self.t = hms.minute('2025001 0000')
        self.day = self.t // hms.DAY
        self.signal = dict(lon=-119, lat=33, quality=True, kind='0', t=self.t)
        self.event = dict(key='test', irwin='one', start=self.t, end=self.t + 180,
                          points=[self.signal])

    def outline(self, name, start, end, density='Light', shape=None):
        return hms.Outline(name, 'GOES-WEST', density, self.t + start, self.t + end,
                           self.shape if shape is None else shape)

    def test_whole_minute_and_interior_required(self):
        ctx = hms.Context([self.outline('single', 0, 0), self.outline('earlier', -60, 0),
                           self.outline('later', 60, 120), self.outline('cross', -60, 60),
                           self.outline('exact', 0, 60, 'Heavy')], {self.day})
        self.assertEqual([o.index for o in ctx.point(self.t, self.point)], ['exact', 'cross'])
        self.assertEqual(ctx.point(self.t, self.shape.exterior.interpolate(1)), [])

    def test_half_open_window_deduplicates_midnight_and_ignores_edge_contact(self):
        touch = self.box(-118, 32, -117, 33)
        ctx = hms.Context([self.outline('all', -60, 0), self.outline('straddles', -120, 0),
                           self.outline('ends-at-cut', 0, 60), self.outline('late', 60, 120),
                           self.outline('touch', 0, 0, shape=touch)], {self.day})
        self.assertEqual(ctx.window(self.t - 60, self.t + 60, self.shape),
                         dict(inside=1, straddling=2, no_daily_record=True))
        self.assertFalse(ctx.window(self.t, self.t + 60, self.shape)['no_daily_record'])
        with self.assertRaises(ValueError):
            ctx.window(self.t, self.t, self.shape)

    def test_polar_quality_and_clock(self):
        ctx = hms.Context([], set())
        for bad in [dict(t=self.t - 60), dict(t=self.t + 1), dict(t=self.t + 180),
                    dict(quality=False), dict(kind='2'), dict(lon=-121)]:
            with self.subTest(change=bad), self.assertRaisesRegex(ValueError, 'Detached polar'):
                hms.analyze(dict(self.event, points=[dict(self.signal, **bad)]), self.shape, ctx)

    def test_spatial_and_temporal_pairs_are_counted_once_per_polar_point(self):
        prior = -hms.DAY
        ctx = hms.Context([self.outline('prior', prior, prior + 60),
                           self.outline('old', -180, -120),
                           self.outline('light', 0, 60), self.outline('heavy', 0, 60, 'Heavy')],
                          {self.day - 1, self.day})
        case = dict(self.event, points=[dict(self.signal, t=self.t + 120), self.signal])
        result = hms.analyze(case, self.shape, ctx)
        self.assertEqual((result['span'], result['first']), (180, self.t))
        self.assertEqual((result['before']['inside'], result['after']['inside']), (1, 2))
        self.assertEqual(result['points'][1], dict(index=1, t=self.t, current=['heavy', 'light'],
                                                    previous=['prior'], date_gap=False))
        self.assertEqual(result['points'][0]['current'], [])
        empty = hms.analyze(dict(self.event, key='other', irwin='two', points=[]), self.shape, ctx)
        self.assertIsNone(empty['first'])
        summary = hms.summarize([result, empty])
        for metric, count in dict(cases=2, polar=1, smoke_both=2, points=2, points_matched=1,
                                  common=1, previous=1, point_missing_date=0).items():
            self.assertEqual(summary[metric], count, metric)

    def test_previous_day_can_be_after_discovery_and_have_missing_coverage(self):
        case = dict(self.event, start=self.t - 2 * hms.DAY)
        ctx = hms.Context([self.outline('prior', -hms.DAY, -hms.DAY + 60)], {self.day - 1})
        result = hms.analyze(case, self.shape, ctx)
        self.assertEqual(result['span'], hms.DAY)
        self.assertEqual((result['previous_points'], result['points_in_smoke']), (1, 0))
        self.assertTrue(result['points'][0]['date_gap'])
        self.assertEqual(result['after']['inside'], 0)
