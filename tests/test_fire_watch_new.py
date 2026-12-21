"""Controls on a separate, developer-only Project X onset interval."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import fire_watch_new as trace


def member(key, day, **changes):
    row = dict(id=key, day=day, size=900, compressed=800, crc=ord(key),
               file=key+'.mp4', first=50, shape=(1280,720))
    return {**row, **changes}


def readings():
    base = datetime(2016,8,18,18,0,0)
    return [[(base+timedelta(seconds=i*2)).isoformat(timespec='milliseconds'), 'fixed']
            for i in range(180)]


class Selection(TestCase):
    def test_no_source_day_or_container_duplicate(self):
        records = [member('a','20160308'), member('b','20160308'),
                   member('c','20160309',crc=ord('a')), member('d','20160310')]
        choices, counts = trace.shortlist(records, {'a'})
        self.assertEqual(counts,[4,1,3,1,1])
        self.assertEqual(choices, [records[-1]])

    def test_reservation_and_previous_binding(self):
        with self.assertRaises(ValueError):
            trace.shortlist([member('a','20170308')],set())
        with self.assertRaises(ValueError):
            trace.shortlist([member('a','20160308')],{'b'})

    def test_require_a_later_mark_and_bounded_ordinary_clip(self):
        records = [member('a','20160203',first=None), member('b','20160408',first=0),
                   member('c','20160409',shape=(640,360)), member('d','20160410',size=2**28),
                   member('e','20160414',file='12 Hour Time Lapse.mp4')]
        self.assertEqual(trace.shortlist(records, set())[0],[])

    def test_offline_cache_miss_never_fetches(self):
        with TemporaryDirectory() as temp, patch.object(trace.source,'fetch') as network:
            with self.assertRaises(ValueError):
                trace.load_video(Path(temp), [], {})
            network.assert_not_called()


class Exposure(TestCase):
    def test_every_possible_reference_is_bracketed(self):
        frames = readings()
        frames[1][1] = 'other'
        frames[-1][0] = frames[-2][0]
        ids, skipped = trace.interval(frames, 50, 7)
        self.assertEqual(ids, list(range(20,118)))
        self.assertEqual(skipped,dict(outside=82,other_pose=1,nonadvancing=1))

    def test_do_not_bridge_cut_clock_break_or_duplicate(self):
        for i in (40,54,90):
            for replacement in (None, ['2016-08-18T18:00:10.000','fixed'],
                                readings()[i-1], [readings()[i][0],'other']):
                frames = readings()
                frames[i] = replacement
                with self.assertRaises(ValueError):
                    trace.interval(frames, 50, 7)
        with self.assertRaises(ValueError):
            trace.interval(readings(), 50, 8)

    def test_offsets_never_impute_labels_before_the_visible_mark(self):
        labels = {50:[dict(keyframe=True,box=(.2,.3,.4,.5))]}
        frames = readings()
        start = trace.frame_row(20,frames,20,7,labels)
        self.assertTrue(start['reset'])
        self.assertIsNone(start['gap_ms'])
        self.assertEqual(start['t_ms'],0)
        self.assertFalse(any(start['labels']))
        for i in range(50,58):
            row = trace.frame_row(i,frames,20,7,labels)
            self.assertEqual(row['gap_ms'],2000)
            self.assertFalse(row['reset'])
            self.assertEqual([j for j,v in enumerate(row['labels']) if v],[i-50])

    def test_reset_long_gap_and_reject_mask_overlap(self):
        frames = readings()
        frames[50][0] = '2016-08-18T18:01:40.010'
        row = trace.frame_row(50,frames,20,0,{})
        self.assertEqual(row['gap_ms'],2010)
        self.assertTrue(row['reset'])
        with self.assertRaises(ValueError):
            trace.frame_row(50,frames,20,0,{50:[dict(box=(.1,.1,.9,.99))]})
