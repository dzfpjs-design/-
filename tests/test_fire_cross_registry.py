"""Boundary tests for the archived crosswalk. No external requests or workers."""
from datetime import datetime, timezone
from io import BytesIO
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image

from scripts import fire_cross_registry as check

FIRE = '20240701_PineFire'
CAM = FIRE+'_pine-n-mobo-c'
UTC = int(datetime(2024, 7, 1, 18, tzinfo=timezone.utc).timestamp())
KEY = '{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}'
PAGE = {'Name': 'Pine Fire', 'Started': '2024-07-01T18:00:35Z', 'UniqueId': 'state-page',
        'Latitude': 33.1, 'Longitude': -117., 'County': 'San Diego',
        'Url': 'https://www.fire.ca.gov/incidents/2024/7/1/pine-fire/'}
OFFICIAL = dict(IncidentName='PINE', UniqueFireIdentifier='2024-CASDU-001234',
                IrwinID=KEY, IsValid=1, CpxID=None, FireDiscoveryDateTime=UTC*1000,
                IncidentTypeCategory='WF', InitialLatitude=33.1, InitialLongitude=-117.)
SHAPE = dict(YEAR_=2024, UNIT_ID='SDU', IRWINID=KEY, FIRE_NAME='PINE',
             ALARM_DATE=UTC*1000, COMPLEX_NAME=None, COMPLEX_ID=None, INC_NUM='1234', OBJECTID=1)
CLAIM = dict(uid=PAGE['UniqueId'], name=PAGE['Name'], discovery_epoch=UTC+35)


def _catalog(pairs):
    def anchor(stamp, delta):
        file = f'{stamp}_{delta:+06}.jpg'
        return f'<a href={file.replace("+", "%2B")}>{file}</a>'
    return '\n'.join(anchor(UTC+t, d) for t, d in pairs)


def _case(issues=(), cloud=None, competing=None, archive=None, clock_conflict=False, duplicate=False):
    f = {FIRE: dict(sequences=[CAM], t0_median=UTC)}
    ref = {FIRE: dict(tier='confirmed', truth=dict(name='PINE', discovery_epoch=UTC))}
    pages = {FIRE: dict(best=CLAIM)}
    keymap = {FIRE: KEY}
    if duplicate:
        keymap['20240701_HillFire'] = KEY
        pages['20240701_HillFire'] = dict(best=dict(uid='another-page'))
    sight = dict(zero=UTC, issues=list(issues), first_minute=[0], clock=dict(affected=clock_conflict),
                 lens=dict(latitude=33., longitude=-117., azimuth_deg=0, horizontal_view_deg=90,
                           match='published_view'))
    return check.assess(FIRE, ({}, f, ref, {}, pages), keymap, {CAM: sight},
                        [OFFICIAL] + ([competing] if competing else []), [cloud or PAGE],
                        archive if archive is not None else [SHAPE])


class RegistryTests(unittest.TestCase):
    def test_independent_camera_clock_including_aliases(self):
        pairs = [(-60, -60), (0, 0), (60, 60)]
        frames, alias = check.frames_from_catalog(_catalog(pairs+[(60, -60)]), UTC)
        self.assertTrue(alias)
        self.assertEqual(frames[UTC+60], f'{UTC+60}_+00060.jpg')
        for extra in ([(60, 60)], [(60, 12)], [(120, 121)]):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                check.frames_from_catalog(_catalog(pairs+extra), UTC)
        with self.assertRaises(ValueError):
            check.frames_from_catalog(_catalog(pairs), UTC+1)

    def test_immutable_image_matches_source_timestamp_and_camera(self):
        name = f'{UTC}_+00000.jpg'
        row = dict(group=CAM, file='frames/'+CAM+'/'+name, timestamp=UTC, onset=UTC,
                   t=0, view='pine-n-mobo-c', origin='hpwren', url=check.BASE+CAM+'/'+name)
        with BytesIO() as buf:
            Image.new('RGB', (9, 4)).save(buf, 'JPEG')
            jpg = buf.getvalue()
        row['sha256'] = check.sha(jpg)
        with patch.object(Path, 'read_bytes', return_value=jpg):
            def verify(item):
                return check.verify_image(Path.cwd(), check.LIBRARY, item,
                                          dict(seq=CAM, camera=row['view'], t0=UTC), name, {})
            self.assertEqual(verify(row)['size'], [9, 4])
            for changes in (dict(url='https://invalid.test/'+name), dict(sha256='a'*64),
                            dict(timestamp=UTC+1), dict(file='../'+name), dict(view='pine-w-mobo-c')):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    verify(dict(row, **changes))

    def test_date_exclusion_protects_other_cameras_even_when_names_differ(self):
        index = ({}, {FIRE: dict(sequences=[CAM])},
                 {FIRE: dict(tier='probable', truth=dict(irwin=KEY))}, {FIRE: dict(corresponds=True)}, {})
        self.assertEqual(check.candidates(index, [], {CAM})[0], [FIRE])
        training = [dict(group='20240701_FIRE_x-s-mobo-c')]
        self.assertEqual(check.candidates(index, training, {CAM})[0], [])

    def test_same_exposure_alias_or_same_bytes_never_count_twice(self):
        rows = {i: dict(camera=cam, frames=[dict(stamp=t, sha256=d)], issues=[])
                for i, (cam, t, d) in enumerate([('a', 1, 'x'), ('a', 1, 'y'), ('b', 2, 'x'), ('c', 1, 'z')])}
        check.quarantine_duplicates(rows)
        self.assertEqual([v['issues'] for v in rows.values()], [['duplicate_exposure']]*3+[[]])

    def test_agency_identity_survives_clock_or_reuse_but_not_conflicting_key(self):
        clean = _case()
        self.assertTrue(clean['replay_candidate'])
        self.assertFalse(clean['independent_blind'] or clean['first_smoke_truth'] or clean['field_confirmed'])
        for reason in ('image_clock_conflict', 'external_training_or_selection', 'duplicate_exposure'):
            held = _case([reason], clock_conflict=reason == 'image_clock_conflict')
            self.assertTrue(held['common_agency_key'] and held['camera_name_alignment'])
            self.assertFalse(held['replay_candidate'])
        self.assertTrue(_case(archive=[dict(SHAPE, IRWINID=None)])['common_agency_key'])
        conflict = _case(archive=[dict(SHAPE, IRWINID=KEY.replace('a', 'b'))])
        self.assertFalse(conflict['common_agency_key'])
        self.assertIn('state_id_conflict', conflict['issues'])
        self.assertFalse(_case(archive=[dict(SHAPE, COMPLEX_NAME='A')])['common_agency_key'])
        self.assertFalse(_case(archive=[])['common_agency_key'])

    def test_not_all_coincidences_establish_camera_identity(self):
        duplicate = _case(duplicate=True)
        self.assertIn('external_id_collision', duplicate['issues'])
        self.assertTrue(duplicate['common_agency_key'])
        self.assertFalse(duplicate['camera_name_alignment'])
        self.assertEqual(len(duplicate['collision']['archive_pages']), 2)
        near = dict(OFFICIAL, IncidentName='OTHER', IrwinID=KEY.replace('a', 'e'),
                    UniqueFireIdentifier='2024-CASDU-001235')
        other = _case(competing=near)
        self.assertTrue(other['camera_name_alignment'])
        self.assertFalse(other['unique_in_view'] or other['replay_candidate'])
        same = _case(competing=dict(near, IncidentName='PINE'))
        self.assertIn('same_name_within_six_hours', same['issues'])
        self.assertFalse(same['camera_name_alignment'])
        wrong = _case(cloud=dict(PAGE, Name='Pine 2 Fire'))
        self.assertIn('registry_name_conflict', wrong['issues'])
        self.assertFalse(wrong['camera_name_alignment'])

    def test_missing_or_tampered_cache_does_not_go_online(self):
        with patch.object(check.subprocess, 'run') as network:
            with patch.object(Path, 'exists', return_value=False), self.assertRaises(ValueError):
                check.snapshot(Path.cwd(), 'missing.json', check.CALI, {}, False)
            with patch.object(Path, 'read_bytes', return_value=b'[]'), self.assertRaises(ValueError):
                check.snapshot(Path(__file__).parent, Path(__file__).name, check.CALI, {}, False, '0'*64)
            with self.assertRaises(ValueError):
                check.publish(Path.cwd(), {'changed': True})
            network.assert_not_called()

    @unittest.skipUnless(os.getenv('GA_FIRE_CROSS_ROOT'), 'Requires private archived originals')
    def test_pinned_replay_corpus_and_both_incident_numbers(self):
        root = Path(os.environ['GA_FIRE_CROSS_ROOT'])
        with patch.object(check.subprocess, 'run', side_effect=AssertionError('Offline replay only')):
            report = check.build(root)
            check.publish(root/check.OUT, report)
        counts = report['totals']
        keys = ('selected', 'series', 'frames', 'common_agency_key', 'common_named', 'common_unique',
                'replay_candidate', 'perimeter_and_clocks', 'independent_blind', 'first_smoke_truth')
        self.assertEqual([counts[k] for k in keys], [48, 49, 429, 29, 12, 8, 3, 2, 0, 0])
        pala, = [i for i in report['cases'] if i['fire_id'] == '20250121_PalaFire']
        self.assertFalse(pala['camera_name_alignment'])
        self.assertEqual({r['UniqueFireIdentifier'] for r in pala['collision']['alternatives']},
                         {'2025-CASDU-001472', '2025-CASDU-001473'})


if __name__ == '__main__':
    unittest.main()
