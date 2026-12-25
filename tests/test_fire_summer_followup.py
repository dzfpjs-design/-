"""Offline follow-up selection using registration metadata only."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import fire_summer_followup as follow


def row(uid, time, lat, camera, cover='10'):
    view = dict(station=camera, camera=camera, lon=-117.1, lat=lat, km=9., margin=10.,
                azimuth=90, hfov=90, height_m=5, parts=[dict(stem=uid)])
    return dict(uid=uid, number=uid, day='20260728', reported=time, view=view,
                point=dict(lat=lat,lon=-117.), size=1, initial_cover=cover, mapped_cover=cover,
                nearby=0, gap_m=5)


class Selection(TestCase):
    def test_only_clock_gaps_outside_the_window_may_be_ignored(self):
        key = '20260808_wilson-n-mobo-c_Q6'
        base = int(datetime(2026,8,8,15,tzinfo=follow.intake.old.ZONE).timestamp())
        part = dict(stem=key,start=67,stop=127)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            for gap,expected in [(1,True),(66,True),(67,False),(125,False),(127,True)]:
                raw = ''.join(f'{base+60*i}.jpg\n' for i in range(180) if i!=gap).encode()
                (path/(key+'.txt')).write_bytes(raw)
                receipt = dict(status='clock_rejected',files=dict(txt=sha256(raw).hexdigest()))
                self.assertEqual(follow.checked_window(path,part,receipt),expected)
                self.assertFalse(follow.checked_window(path,part,dict(receipt,status='mp4_403')))
                (path/(key+'.txt')).write_bytes(b'changed')
                with self.assertRaises(ValueError):
                    follow.checked_window(path,part,receipt)

    def test_refusal_stops_window_and_never_attempts_clock_recovery(self):
        one = row('a',10000,33,'A')
        one['view']['parts'].append(dict(stem='other'))
        with patch.object(follow.intake.old,'fetch_part',return_value=dict(status='mp4_403')) as fetch:
            self.assertEqual(follow.acquire('folder',[one],window=True),{'a'})
            fetch.assert_called_once_with('folder','a')

    def test_first_pass_and_checked_inventory_are_reproducible(self):
        key = '20260808_wilson-n-mobo-c_Q6'
        plan = dict(rows=[dict(view=dict(parts=[dict(stem=key)]))])
        old = follow.intake.old
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first = old.receipt_for(folder,key)
            raw = b'1584550000.jpg\n'
            (folder/(key+'.txt')).write_bytes(raw)
            receipt = dict(stem=key,status='clock_rejected',files=dict(txt=sha256(raw).hexdigest()))
            follow.freeze(first,receipt)
            second = dict(receipt,status='mp4_403')
            follow.freeze(old.receipt_for(folder,key,recovery=True),second)
            self.assertEqual(old.media_inventory(folder,plan,set(),include_recovery=False),
                             ({key:receipt},{},{}))
            self.assertEqual(old.media_inventory(folder,plan,set()),({key:second},{},{key:receipt}))

    def test_refusals_and_existing_files_never_replaced(self):
        denied = row('a',10000,33,'new')
        denied['view']['parts'].append(dict(stem='blocked'))
        result = follow.choose([], [denied,row('b',20000,34,'old')],
                               {'blocked':dict(status='mp4_403'),'b':dict(status='complete')},{},set())
        self.assertEqual(result['reasons'],dict(refused=1,previous_media=1))
        self.assertEqual(result['shortlist'],[])

    def test_near_cross_day_time_and_previous_identity(self):
        original = row('old',10000,33,'old')
        near = row('close',17000,33.01,'other')
        near['day'] = '20260729'
        candidates = [near,row('overlap',13720,35,'x'),row('used',20000,35,'new')]
        result = follow.choose([original],candidates,{}, {},{'used'})
        self.assertEqual(result['reasons'],dict(previous_window_or_proximity=2,
                                                previous_identity_or_context=1))

    def test_unrelated_same_day_kept_with_unknown_access_and_no_media(self):
        candidates = [row('a',20000,34,'A','50'),row('b',20000,34,'B','10'),
                      row('c',30000,35,'C','10'),row('d',40000,36,'D','10')]
        cases = dict(old={'old','shared'},a={'a'},b={'b','link'},c={'c','link'},d={'d','shared'})
        with patch.object(follow,'exposure',side_effect=lambda r,_:cases[r['uid']]):
            result = follow.choose([row('old',10000,33,'old')],candidates,{}, {},set())
        entry, = result['shortlist']
        self.assertEqual(entry['row']['uid'],'b')
        self.assertEqual(entry['access'],'unknown')
        self.assertTrue(entry['new_camera'] and entry['tree_both'])
        self.assertEqual(result['reasons'],dict(previous_identity_or_context=1,followup_conflict=2))
        self.assertFalse(result['executable'] or result['accepted_events'] or result['acceptance'])
