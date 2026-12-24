"""Offline scheduling and reference integrity. No real cameras or model calls."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    import cv2
    from PIL import Image
except ImportError:
    raise unittest.SkipTest('Requires smoke inference environment')

from scripts import fire_backdrop_capacity as capacity
from scripts.fire_watch_shards import owners, checked, summary, REFERENCE
from scripts.fire_onset import read, fingerprint


def verified(folder):
    stats = read(folder/'summary.json')
    plan = read(folder/'protocol.json', stats['protocol'])
    raw = (folder/'timing.jsonl').read_bytes()
    if (fingerprint(raw) != stats['timing'] or plan['reference'] != REFERENCE
            or plan['models'] != [capacity.check.PRIMARY,capacity.check.SECONDARY]
            or plan['slots'] != capacity.SLOTS or plan['waves'] != capacity.WAVES):
        raise ValueError('Unverified timing data or wrong workload')
    rows = [json.loads(s) for s in raw.splitlines()]
    if dict(summary(rows), protocol=stats['protocol'], timing=stats['timing']) != stats:
        raise ValueError('Incorrect totals')
    decisions = {}
    for wave in range(1,capacity.WAVES+1):
        batch = [r for r in rows if r['wave']==wave]
        checked(batch,batch,range(capacity.SLOTS))
        for r in batch:
            if (r['partition'] != r['slot'] % plan['partitions'] or
                    len(r['decisions']) != 64 or len(bytes.fromhex(r['decisions'])) != 32):
                raise ValueError('Bad partition or decision digest')
            decisions[r['slot'],wave] = tuple(r[k] for k in
                ('partition','clip','ready','alarm_times','decisions','changed','alerts'))
    if len(rows) != len(decisions):
        raise ValueError('Invalid wave count')
    return {k:v for k,v in plan.items() if k!='pipeline'}, decisions


def result(slot, **changes):
    return dict(dict(slot=slot,wave=1,clip='clip',ready=5.,started=6.,done=7.,
                     changed=0,alerts=1,differences=0,recovered=0,
                     decisions='a'*64,alarm_times=[4.]*changes.get('alerts',1)),**changes)


class TestPartitions(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('GA_FIRE_SHARD_PAIR'), 'Needs two private timing archives')
    def test_every_batch_matches_across_releases(self):
        left, right = [Path(path).resolve() for path in json.loads(os.environ['GA_FIRE_SHARD_PAIR'])]
        self.assertNotEqual(left,right)
        old, previous = verified(left)
        new, current = verified(right)
        self.assertEqual(old,new)
        self.assertEqual(len(current),capacity.SLOTS*capacity.WAVES)
        for key in sorted(previous):
            self.assertEqual(previous[key],current[key],key)

    def test_balanced_and_exhaustive(self):
        for n in (1,2,3):
            groups = [owners(295,n,i) for i in range(n)]
            self.assertEqual(sorted(j for s in groups for j in s),list(range(295)))
            self.assertLessEqual(max(map(len,groups))-min(map(len,groups)),1)
            for group in groups:
                self.assertEqual(len({x%11 for x in group}),11)
        for case in [(0,1,0),(5,1,1),(5,3,-1),(1,2,0)]:
            with self.assertRaises(ValueError):
                owners(*case)

    def test_reject_corruption_even_if_aggregate_totals_are_unchanged(self):
        ref = [result(0),result(1,alerts=0)]
        checked(ref[::-1],ref,range(2))
        for patch_row in [dict(slot=1),dict(wave=0),dict(clip='wrong'),dict(ready=4.),
                          dict(done=5.),dict(done=float('nan')),dict(started=1.),dict(changed=1),
                          dict(recovered=1),dict(differences=1),dict(decisions='b'*64),dict(alarm_times=[3.])]:
            with self.subTest(patch_row=patch_row), self.assertRaises(ValueError):
                checked([dict(ref[0],**patch_row),ref[1]],ref,range(2))
        for bad in [ref[:1],ref*2,[result(0,alerts=0),result(1)]]:
            with self.assertRaises(ValueError):
                checked(bad,ref,range(2))

    def test_distinguish_start_time_from_age_at_delivery(self):
        records = [result(0,done=60.),result(1,done=65.),result(2,done=65.01,alerts=2)]
        stats = summary(records)
        self.assertEqual(stats['within_minute'],1)
        self.assertEqual(stats['late'],1)
        self.assertEqual(stats['late_alert_frames'],2)

    def test_measure_each_alarm_from_its_own_frame_time(self):
        items = [result(0,done=35.,alerts=2,alarm_times=[4.,5.]),
                 result(1,done=35.01,alerts=0,alarm_times=[])]
        stats = summary(items)
        self.assertEqual(stats['alarm_frames_over_30s'], 1)
        self.assertEqual(stats['batches_over_30s'], 1)
        for clocks in ([4.], [5.,6.], [4.,float('nan')]):
            with self.assertRaises(ValueError):
                summary([dict(items[0],alarm_times=clocks)])

    def test_same_outputs_must_also_keep_scope_and_background(self):
        context = dict(scope_id='field',source_id='one',view_id='north',threshold=.5,
                       _segment={'segment':'capture'})
        history = dict(binding=capacity.check.fire_temporal.signature(context,'capture'),batch=1)
        digest = capacity.decision_hash([{'score':.6}],history,context)
        self.assertNotEqual(digest,capacity.decision_hash([{'score':.61}],history,context))
        self.assertNotEqual(digest,capacity.decision_hash([{'score':.6}],dict(history,batch=2),context))
        with self.assertRaises(ValueError):
            capacity.decision_hash([],history,dict(context,source_id='two'))

    def test_reject_wrong_order_and_out_of_partition_before_inference(self):
        samples = [('clip',[(i,i/4,b'jpeg',{}) for i in range(10)])]
        measure = capacity.measurements(samples,'pin',{},[1])
        with patch.object(capacity.check.worker,'analyze') as analyze:
            with self.assertRaises(KeyError):
                measure(0,0,0,0)
            with self.assertRaises(ValueError):
                measure(1,1,0,0)
            analyze.assert_not_called()

    def test_cpu_difference_stops_trial_and_releases_models(self):
        with patch.object(capacity,'processor',return_value={}), \
                patch.object(capacity,'measurements',return_value=lambda *args:{'differences':1,'recovered':0}), \
                patch.object(capacity.check.worker,'close_workers') as stop:
            with self.assertRaisesRegex(ValueError,'CPU reference changed'):
                capacity.recheck_cpu([('clip',[])])
            stop.assert_called_once_with()
