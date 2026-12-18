"""Protect the solar-season split, the comparison baseline and the cost of hiding fire evidence."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import json
import os

from scripts.fire_orbit_check import (DIRECTORY, FIRST, HISTORY, METHODS, PLAN, PLAN_SHA,
                                      Point, Registry, compare, distance_km, evaluate, improves,
                                      points, score, seasonal, source)
from scripts.fire_state_archive import save


CASE = Point(FIRST, 'Terra', '1020', 'N', -38.0, 144.0, (2970, 4555))
DAYS = ('2019-01-01', '2019-01-02', '2019-06-01', '2019-04-05', '2019-08-08', '2019-09-10')


def events(kind='2'):
    return [(replace(CASE, day=day), kind) for day in DAYS]


def flags(*names):
    return {m: m in names for m in METHODS}


def row(day):
    return ['-38.0', '144.0', '', '', '', day, '0910', 'Terra', 'MODIS', '80', '', '', '', 'N', '2']


class OrbitTests(TestCase):
    def test_history_and_current_label_cannot_drive_season_method(self):
        with self.assertRaises(ValueError):
            Registry(events() + [(CASE, '2')])
        registry = Registry(events())
        self.assertTrue(registry.predict(CASE)['prior_type'])
        self.assertFalse(Registry(events('0')).predict(CASE)['prior_type'])
        for label in ('0', '2', '3'):
            answer = Registry(events(label)).predict(CASE)
            self.assertTrue(answer['season_point'] and answer['season_cell'])
        with self.assertRaises(ValueError):
            registry.predict(replace(CASE, day='2020-02-04'))

    def test_three_quarters_need_two_distinct_days_each(self):
        self.assertTrue(seasonal(DAYS))
        self.assertFalse(seasonal(DAYS[:-1] + (DAYS[-2],)*5))
        self.assertFalse(seasonal(['2019-09-30', '2019-10-01'] * 8))

    def test_nearby_fine_location_and_distant_location_in_same_cell(self):
        registry = Registry(events())
        adjacent = replace(CASE, lat=-38.001, lon=143.999, cell=(2969, 4555))
        far = replace(CASE, lat=-38.012)
        self.assertLess(distance_km(adjacent, CASE), 1)
        self.assertGreater(distance_km(far, CASE), 1)
        self.assertEqual(registry.predict(adjacent), flags('season_point'))
        self.assertTrue(registry.predict(far)['season_cell'])
        self.assertFalse(registry.predict(far)['season_point'])

    def test_mixed_cell_and_new_vegetation_cost_cannot_be_offset(self):
        hit = flags('season_cell')
        old = flags('prior_type')
        samples = [(CASE, hit, '2'), (replace(CASE, platform='Aqua'), hit, '2')]
        self.assertTrue(improves(score(compare(samples)), 'season_cell'))
        other = replace(CASE, day='2020-03-04')
        mixed = samples + [(other, flags(), '0'), (other, hit, '2')]
        counts = score(compare(mixed))
        self.assertEqual(counts['fixed']['total'], 1)
        self.assertEqual(counts['mixed']['season_cell']['gained'], 1)
        self.assertFalse(improves(counts, 'season_cell'))
        exchanged = samples + [(other, old, '0'), (replace(other, cell=(1, 2)), hit, '0')]
        self.assertFalse(improves(score(compare(exchanged)), 'season_cell'))

    def test_coverage_pins_and_clock_order(self):
        with patch('scripts.fire_orbit_check.grid_cell', return_value=CASE.cell):
            valid = [row('2020-02-04'), row(FIRST), row('2020-05-02')]
            self.assertEqual(len(list(points(valid, None, 'MODIS'))), 1)
            for broken in (valid[1:], valid[:-1], valid[::-1]):
                with self.assertRaises(ValueError):
                    list(points(broken, None, 'MODIS'))
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertEqual(save(directory/'plan.json', PLAN), PLAN_SHA)
            (directory/HISTORY).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
                source(directory, HISTORY, False)

    @skipUnless(os.getenv('GA_FIRE_ORBIT'), 'Needs private satellite research records')
    def test_offline_replay(self):
        path = Path(os.environ['GA_FIRE_ORBIT'])
        with patch('scripts.fire_orbit_check.urlopen', side_effect=AssertionError('offline only')):
            evaluate(path)
        results = json.loads((path/DIRECTORY/'report.json').read_bytes())
        self.assertEqual(results['plan'], PLAN_SHA)
        self.assertEqual(set(results['checks']), {'MODIS', 'VIIRS'})
        for item in results['checks'].values():
            self.assertGreater(item['counts']['fixed']['total'], 0)
            self.assertGreater(item['counts']['vegetation']['total'], 0)
