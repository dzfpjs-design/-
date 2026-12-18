"""The historical origin ledger cannot re-label a frame or count an alternate ID as another fire."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import json
import os

from scripts.fire_origin import OUT, SOURCES, View, acquire, guard, read_view, resolve, run


def event(key, group, digest):
    return dict(state_id='s'+key, irwin='i'+key, dispatch='d'+key, withheld=[],
                views=[dict(group=group, frames=[dict(stamp=100, sha256=digest)])])


class OriginTests(TestCase):
    def test_same_day_different_fires_two_cameras_and_one_held_identifier(self):
        one = event('1', '20250107_X_east', 'one')
        one['views'].extend(event('1', '20250107_X_south', 'two')['views'])
        two = event('2', '20250107_Y_north', 'three')
        guard([one, two])
        one['withheld'].append(dict(irwin='i2', dispatch='other'))
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            guard([one, two])

    def test_duplicate_digest_or_same_capture_across_names(self):
        one = event('1', '20170708_Whittier_syp-n-mobo-c', 'd1')
        for group, digest in [('20170708_Fire_syp-n-mobo-c', 'd2'), ('20170708_Z_elsewhere', 'd1')]:
            with self.subTest(group=group), self.assertRaisesRegex(ValueError, 'Duplicate'):
                guard([one, event('2', group, digest)])

    def test_exact_dispatch_and_irwin_required_despite_matching_number(self):
        spec = next(x for x in SOURCES if x.name == 'Eaton')
        uid = '{72660ADC-B5EF-4D96-A33F-B4EA3740A4E3}'
        row = dict(UniqueFireIdentifier=spec.dispatch, IrwinID=uid, IsValid=1, IncidentTypeCategory='WF',
                   CpxID=None, POOState='US-CA', FireDiscoveryDateTime=1736302727000, IncidentSize=14021,
                   InitialLatitude=None, InitialLongitude=None, mapLatitude=34.19, mapLongitude=-118.11)
        state = dict(OBJECTID=8, FIRE_NAME='EATON', STATE='CA', COMPLEX_ID=None, INC_NUM='00009087',
                     IRWINID=uid, ALARM_DATE=1736294400000, GlobalID='s1', UNIT_ID='LAC')
        rings = [[(-119, 34), (-118, 34), (-118, 35), (-119, 35), (-119, 34)]]
        _, ledger = resolve(spec, [row], state, rings)
        self.assertEqual(ledger['state_day'], '20250108')
        self.assertTrue(ledger['discovery'].startswith('2025-01-07T18:18:47'))
        self.assertTrue(ledger['points']['mapped']['inside'])
        self.assertIsNone(ledger['points']['initial'])
        self.assertFalse(ledger['eligible_for_blind_60s'])
        for change in [dict(IRWINID=None), dict(INC_NUM='00009088'), dict(ALARM_DATE=1736380800000)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                resolve(spec, [row], state | change, rings)
        with self.assertRaises(ValueError):
            resolve(spec, [row, row | dict(UniqueFireIdentifier='2025-CAOTHER-009087')], state, rings)

    def test_thumbnail_missing_or_tampered_and_time_endpoint(self):
        group = '20250107_PalisadesFire_dwpgm-s-mobo-c'
        view = View(group, 'test', 1000, sha256(b'ab').hexdigest(), '', (0, 60))
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base/'样本库'
            frames = root/'frames'/group
            frames.mkdir(parents=True)
            catalog = root/'catalog'/group/'index.html'
            catalog.parent.mkdir(parents=True)
            catalog.write_text('>1000_+00000.jpg</a>>1060_+00060.jpg</a>')
            (frames/'1000_+00000.jpg').write_bytes(b'a')
            last = frames/'1060_+00060.jpg'
            args = (base, view, {group+'/1060_+00060': [1, 1, 2, 3]}, {'dwpgm-s-mobo-c': {}}, {}, False)
            with self.assertRaises(FileNotFoundError):
                read_view(*args)
            last.write_bytes(b'b')
            data = read_view(*args)
            self.assertEqual(data['first_box_s'], 60)
            self.assertIsNone(data['frames'][0]['box'])
            last.write_bytes(b'c')
            with self.assertRaisesRegex(ValueError, 'content changed'):
                read_view(*args)
            with patch('scripts.fire_origin.urlopen') as request, self.assertRaises(ValueError):
                acquire(last, 'https://example.invalid', True, sha256(b'b').hexdigest())
            request.assert_not_called()

    @skipUnless(os.getenv('GA_FIRE_RESEARCH'), 'Private evidence not present')
    def test_private_ledger_offline(self):
        base = Path(os.environ['GA_FIRE_RESEARCH'])
        with patch('scripts.fire_origin.urlopen', side_effect=AssertionError('offline replay')):
            digest = run(base)
        raw = (base/OUT/'事件与画面.json').read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), digest)
        records = json.loads(raw)['events']
        self.assertEqual(len(records), 6)
        self.assertEqual(sum(len(x['frames']) for r in records for x in r['views']), 54)
        self.assertFalse(any(r['eligible_for_blind_60s'] for r in records))
        eaton = next(r for r in records if r['name'] == 'Eaton')
        frame = eaton['views'][0]['frames'][4]
        self.assertEqual((frame['archive_s'], frame['camera_s']), (-2, 0.502))
        self.assertFalse(eaton['views'][0]['station']['within'])
        pali = next(r for r in records if r['name'] == 'Palisades')
        self.assertEqual(len(pali['views']), 2)
        self.assertEqual(pali['withheld'][0]['dispatch'], '2025-CALFD-000001')
