"""Label-independent checks for the train-only repeated-location counterexample."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts import fire_same_location as case


def frame(sec,p=.61,area=(.4,.4,.5,.5),*,matches=True,smoke=True):
    return dict(time=f'2023-10-23T08-08-{sec:02d}',area=area if p>=.5 else None,primary=p,
                secondary=.1,matches=['old'] if matches else [],labels=[area] if smoke else [],
                primary_iou=.8,secondary_iou=0.)


class SameLocation(unittest.TestCase):
    def test_decisions_do_not_read_truth_or_peek_ahead(self):
        rows = [frame(1),frame(3),frame(4)]
        before = case.classify(rows)
        self.assertEqual(case.classify(rows[:1]),before[:1])
        self.assertEqual(case.classify([dict(r,labels=[],primary_iou=None) for r in rows]),before)
        self.assertEqual([r['adjacent_pair'] for r in before],[False,True,True])
        self.assertFalse(any(r['drop_on_history'] for r in before))

    def test_pair_needs_close_adjacent_localized_detections(self):
        for frames in ([frame(1),frame(12)], [frame(1),frame(2,.3),frame(3)],
                       [frame(1),frame(2,area=(.1,.1,.2,.2))]):
            self.assertFalse(any(r['adjacent_pair'] for r in case.classify(frames)))
        self.assertTrue(case.classify([frame(1),frame(11)])[1]['adjacent_pair'])
        for bad in ([frame(2),frame(1)], [frame(1),frame(1)], [frame(1,area=None)]):
            with self.assertRaises(ValueError):
                case.classify(bad)

    def test_annotation_is_not_ignition_and_no_detection_is_not_zero_seconds(self):
        rows = [frame(1,smoke=False),frame(22,.4),frame(26),frame(31)]
        result = case.evaluate(rows)
        self.assertEqual(result['primary']['negative_triggers'],1)
        self.assertEqual(result['primary']['first_located_after_first_annotation_s'],4)
        self.assertEqual(result['adjacent_pair']['first_located_after_first_annotation_s'],9)
        self.assertIsNone(result['drop_on_history']['first_located_after_first_annotation_s'])
        self.assertEqual(case.evaluate([frame(1,matches=False)])['drop_on_history']['located'],1)

    def test_redirect_or_tamper_rejected_before_parquet_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            dest = root/'同源复测'/'pieces'/f'{case.SHARD}.1-5.bin'
            dest.parent.mkdir(parents=True)
            dest.write_bytes(b'1234')
            pin = case.checksum(b'1234')
            self.assertEqual(case.block(root,1,5,pin),b'1234')
            dest.write_bytes(b'0000')
            with self.assertRaises(ValueError):
                case.block(root,1,5,pin)
            dest.rename(root/'other')
            dest.symlink_to(root/'other')
            with self.assertRaises(ValueError):
                case.block(root,1,5,case.checksum(b'0000'))

    @unittest.skipUnless(os.getenv('GA_SAME_LOCATION_ROOT'),'Opened training archive and local models required')
    def test_fixed_training_case(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory).resolve()
            digest = case.run(Path(os.environ['GA_SAME_LOCATION_ROOT']),dest)
            data = (dest/'result.json').read_bytes()
            self.assertEqual(case.checksum(data),digest)
            report = json.loads(data)
            self.assertIs(report['acceptance'],False)
            self.assertEqual((len(report['prior']),len(report['current'])),(3,10))
            results = report['results']
            for policy,located,seconds,negative in [
                ('primary',5,3,1), ('secondary',1,59,1), ('adjacent_pair',1,8,0), ('drop_on_history',0,None,0)]:
                self.assertEqual(results[policy],dict(located=located,unlocated=0,
                    first_located_after_first_annotation_s=seconds,negative_triggers=negative))
            selected, = [r for r in report['current'] if r['time']==case.CURRENT]
            self.assertEqual(selected['matches'],list(case.PRIOR))
            photo, = dest.glob('*.jpg')
            self.assertEqual(case.checksum(photo.read_bytes()),selected['key'])
