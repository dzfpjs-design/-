"""Offline clocks only. No media, predictions or pixel labels."""
from datetime import datetime, timezone
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_cite_clock as clock
from scripts.fire_occurrence_source import verified_json

PATH = os.getenv('GA_FIRE_CITE_CLOCK')
PIN = '3545ade4da4ebbd2c779af420e349a9cc73ad365f48c20986c8eecacbd339fe5'


class ClockTests(TestCase):
    def test_winter_summer_and_ambiguous_or_missing_hours(self):
        for month,offset in [(1,1),(7,2)]:
            ts = clock.epoch(f'2020_{month:02d}_14T15_03_01')
            self.assertEqual(datetime.fromtimestamp(ts,timezone.utc).hour,15-offset)
        for stamp in ['2020_10_25T02_33_00','2020_03_29T02_33_00']:
            with self.assertRaises(ValueError):
                clock.epoch(stamp)

    def test_require_exact_epoch_set_split_and_uniqueness(self):
        page = b'<a href=1598900418.jpg><a href="1598900478_%2B00060.jpg">'
        frames = {1598900418:'test/a.jpg',1598900478:'test/b.jpg'}
        matched = clock.align(page,frames,'test')
        self.assertEqual(matched[1]['original'],'1598900478_%2B00060.jpg')
        for broken in [page+page, page.replace(b'0418',b'0417')]:
            with self.assertRaises(ValueError):
                clock.align(broken,frames,'test')
        with self.assertRaises(ValueError):
            clock.align(page,frames,'val')

    def test_group_indices_are_not_camera_indices(self):
        frames = [dict(epoch=t,frame=str(t)) for t in (0,300,360)]
        row = dict(contiguous_group='1',L_group_frame_index='0',R_group_frame_index='1',
                   L_frame='300',R_frame='360',L_timestamp='1970-01-01T01:05:00',
                   R_timestamp='1970-01-01T01:06:00',interval_seconds='60',confidence='high')
        self.assertEqual(clock.interval(row,frames)['R'],360)
        for change in [dict(contiguous_group='0'),dict(R_frame='359'),dict(interval_seconds='59'),
                       dict(R_timestamp='1970-01-01T01:06:01')]:
            with self.assertRaises(ValueError):
                clock.interval(row | change,frames)

    def test_camera_variations_share_day_name_only(self):
        first = clock.group_name('20190814_FIRE-pi-s-mobo-c')
        second = clock.group_name('20190814_FIRE_om-e-mobo-c')
        self.assertEqual(first[0],second[0])
        self.assertNotEqual(first[1],second[1])

    def test_generic_name_does_not_hide_identical_camera_times(self):
        first = dict(day_name='20200101_a',name='20200101_a_camera',camera='camera',
                     frames=[dict(epoch=1),dict(epoch=2)])
        other = first | dict(day_name='20200101_fire',name='20200101_FIRE_camera')
        result = clock.overlap_screen([first],[other])
        self.assertEqual(result['remaining'],[])
        held, = result['quarantined']
        self.assertFalse(held['same_day_name'])
        self.assertEqual(held['same_camera_epochs'],{first['name']:2})

    @skipUnless(PATH,'Set GA_FIRE_CITE_CLOCK for existing offline clock manifest')
    def test_all_verified_exposures(self):
        manifest = verified_json(Path(PATH)/'clock.json',PIN)
        self.assertFalse(manifest['acceptance'] or manifest['field_evidence'])
        self.assertEqual(manifest['bundle'],clock.SHA)
        rows = manifest['records']
        self.assertEqual(len({r['name'] for r in rows}),149)
        endpoints = 0
        for row in rows:
            seen = set()
            for frame in row['frames']:
                ts = frame['epoch']
                self.assertEqual(int(frame['original'][:10]),ts)
                self.assertEqual(clock.epoch(frame['frame'][-23:-4]),ts)
                self.assertNotIn(ts,seen)
                seen.add(ts)
            self.assertEqual(max(seen)-min(seen),row['span_s'])
            if row['role']=='onset':
                for key in ('L','R'):
                    self.assertIn(row['human'][key],seen)
                    endpoints+=1
        self.assertEqual(endpoints,254)
        self.assertEqual(manifest['summary']['intervals_le60'],60)
        self.assertEqual(manifest['summary']['no_smoke']['frames'],1712)
        self.assertEqual(manifest['summary']['no_smoke_outside_overlap']['span_s'],57600)
        check = verified_json(Path(PATH)/'overlap.json',
                              '53aae75c49b2da737766836a74724f983bd3137306d6d284c6723be71a40e3f9')
        self.assertEqual(check['clock'],PIN)
        self.assertEqual(check['summary']['span_s'],52800)
        self.assertEqual(check['summary']['frames'],887)
        self.assertNotIn('20190610_FIRE_bh-w-mobo-c',check['remaining'])
        self.assertEqual(len(check['distinct_dates']),8)
