"""Offline scheduling and reference integrity. No real cameras or model calls."""
import unittest
from unittest.mock import patch

try:
    import cv2
    from PIL import Image
except ImportError:
    raise unittest.SkipTest('Requires smoke inference environment')

from scripts import fire_backdrop_capacity as capacity
from scripts.fire_watch_shards import owners, checked, summary


def result(slot, **changes):
    return dict(dict(slot=slot,wave=1,clip='clip',ready=5.,started=6.,done=7.,
                     changed=0,alerts=1,differences=0,recovered=0),**changes)


class TestPartitions(unittest.TestCase):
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
                          dict(recovered=1),dict(differences=1)]:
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
