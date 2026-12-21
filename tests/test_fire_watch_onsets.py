"""Keep real device gaps, native labels and previous exposure provenance."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import fire_watch_onsets as onset
from scripts.fire_watch_clips import OFFLINE


def example(times, first=2, delta=0):
    t = datetime(2016,1,1)
    frames = [[i, [(t+timedelta(milliseconds=v)).isoformat(timespec='milliseconds'), 'a'],
               sha256(bytes([i])).hexdigest()] for i,v in enumerate(times)]
    return dict(name='project00', key='one', raw='raw', clock='clock', xml='xml',
                frames=frames, first=first, delta=delta, thumb=first, count=len(times)-delta,
                labels={first:[dict(box=[.3,.2,.4,.3],keyframe=True)]})


class Onsets(TestCase):
    def test_bracket_earliest_through_latest_and_keep_minute_boundary(self):
        row = example(range(0,160000,5000),first=14,delta=2)
        window = onset.interval(row)
        self.assertEqual(window['indices'],list(range(2,29)))
        self.assertEqual((window['before_ms'],window['after_ms']), (60000,60000))
        self.assertTrue(window['full_minute'])

    def test_no_crossing_pose_clock_or_gap_at_an_ambiguous_onset(self):
        for fault in ('pose_changed','missing_clock','clock_reversed','same_time','gap_over_limit'):
            row = example(range(0,9000,1000),delta=1)
            z = row['frames']
            if fault=='pose_changed':
                z[3][1][1]='b'
            elif fault=='missing_clock':
                z[3][1]=None
            elif fault=='clock_reversed':
                z[3][1]=z[0][1]
            elif fault=='same_time':
                z[3][1]=z[2][1]
            else:
                z[3][1]=example([9000])['frames'][0][1]
            for mode in (True,False):
                w = onset.interval(row,deduplicate=mode)
                self.assertEqual(w,dict(indices=[],reason='onset_'+fault,at=3))

    def test_steps_over_six_seconds_stop_and_short_windows_are_explicit(self):
        row = example([0,6010,7010,13010,19020,20030])
        for mode in (False,True):
            w = onset.interval(row,deduplicate=mode)
            self.assertEqual(w['indices'],[1,2,3])
            self.assertFalse(w['full_minute'])
            self.assertEqual(w['left'],w['right'])
            self.assertEqual(w['right'],'gap_over_limit')
        row['frames'][1][1][1]='b'
        self.assertEqual(onset.interval(row)['reason'],'no_bracketing_context')

    def test_same_time_comparison_does_not_shift_or_pad_strict_frames(self):
        row = example([0,1000,1000,2000,3000,4000,4000,5400,8000],first=3)
        self.assertEqual(onset.interval(row)['indices'],[2,3,4,5])
        extra = onset.interval(row,deduplicate=True)
        self.assertEqual(extra['indices'],[0,1,3,4,5,7,8])
        self.assertEqual(extra['repeated'],[2,6])
        self.assertEqual(extra['before_ms'],2000)
        self.assertEqual(extra['after_ms'],6000)

    def test_only_the_original_photograph_can_be_replayed(self):
        row = example([0,1000,2000,4000,4100,6110,7400],delta=1)
        fixed = dict(clips={'prior':dict(source=row['name'],frames=[
            dict(i=2, sha256=row['frames'][2][2])])}, **OFFLINE)
        plan = onset.make_plan([row],fixed)
        with TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root/'one').mkdir()
            out = root/'out'
            out.mkdir()
            for i in range(len(row['frames'])):
                (root/'one'/f'{i}.jpg').write_bytes(bytes([i]))
            def replay(write=False):
                return onset.collect([row],root,out,plan,'pin',write=write)
            saved = replay(True)
            self.assertEqual(saved,replay())
            self.assertEqual(saved['independent_fires_added'],0)
            self.assertTrue(all(saved[k] is False for k in OFFLINE))
            c = saved['clips']['project00-onset']
            self.assertEqual(c['overlap'],dict(opened_clock=5,thumbnail_frame=True,
                                                fixed_frames=1,fixed_pixels=1))
            frames = c['frames']
            self.assertEqual([f['reset'] for f in frames],[True,False,False,False,True])
            self.assertEqual([[bool(x) for x in f['labels']] for f in frames[:3]],
                             [[False,False],[True,False],[False,True]])
            (out/frames[0]['file']).write_bytes(b'changed')
            with self.assertRaises(ValueError):
                replay()
            with self.assertRaises(ValueError):
                replay(True)
