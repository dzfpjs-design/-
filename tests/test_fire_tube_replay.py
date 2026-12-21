"""Causal assertions for public sequence evaluations. No live source or blind image required."""
import os
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts import fire_named_registry as registry, fire_tube_boxes as detector
from scripts import fire_tube_replay as replay, fire_tube_score as scores
from scripts.fire_occurrence_source import digest, publish

BOX = [.1,.1,.4,.4]
OTHER = [.7,.7,.9,.9]


def mark(i):
    return dict(frame_idx=i,is_gap=False,bbox=[.25,.25,.3,.3])


def coverage(stamps, pads, entries):
    return replay.support(dict(preprocessing=dict(num_truncated=0,num_frames_input=len(stamps),
                                                  padded_frame_indices=pads)),
                          [dict(sha=x) for x in stamps],entries)


def votes(*series):
    return scores.votes(dict(peak=BOX,score=.4),dict(peak=[],all=series))


class SmokeSources(TestCase):
    def test_separate_plumes(self):
        a = dict(score=.6,box=BOX)
        b = dict(score=.5,box=OTHER)
        c = dict(score=.4,box=[.09,.11,.38,.38])
        self.assertEqual(detector.suppress([c,b,a]),[a,b])
        row = dict(score=.6,peak=BOX,boxes=[a,b])
        self.assertEqual(replay.boxes_for(row,'peak'),[a])
        self.assertEqual(replay.boxes_for(row,'all'),[a,b])
        self.assertRaises(ValueError,replay.boxes_for,row,'other')

    @skipUnless(find_spec('numpy'),'Requires specialist Python')
    def test_detector_geometry_and_threshold(self):
        import numpy as np
        raw = np.array([[[100,800,600],[290,600,730],[40,60,120],[50,60,80],[.6,.1,.09]]])
        a,b = detector.locations(raw,(512,1024))
        self.assertEqual(a['box'],[80/1024,9/512,120/1024,59/512])
        self.assertEqual(b['box'],[770/1024,314/512,830/1024,374/512])

    def test_symmetric_padding_never_confirms_a_plume(self):
        count,box = coverage(['a'],[0,1,2,4,5],[mark(i) for i in range(6)])
        self.assertEqual((count,box),(1,BOX))
        self.assertEqual(coverage(['a','a'],[],[mark(0),mark(1)]),(1,BOX))
        self.assertEqual(coverage(['a','b'],[],[mark(0),mark(1)]),(2,BOX))
        self.assertEqual(coverage(['a'],[0,1,2,4,5],[mark(4)]),(0,None))
        self.assertRaises(ValueError,coverage,['a'],[5],[mark(0)])

    def test_no_credit_for_past_detection(self):
        count,box = coverage(['a','b','c'],[],[mark(0),mark(1),dict(frame_idx=2,is_gap=True)])
        self.assertEqual((count,box),(2,None))
        arm = votes(dict(distinct=count,current=box))
        self.assertTrue(arm['all_window']['hit'])
        self.assertIsNone(arm['all_window']['box'])
        self.assertFalse(arm['all_fresh']['hit'] or arm['two_images']['hit'])

    def test_only_the_same_track_can_confirm(self):
        arm = votes(dict(distinct=5,current=None),dict(distinct=1,current=BOX))
        self.assertEqual(arm['all_fresh']['box'],BOX)
        self.assertFalse(arm['two_images']['hit'])
        arm = votes(dict(distinct=1,current=BOX),dict(distinct=2,current=OTHER))
        self.assertEqual(arm['two_images']['box'],OTHER)
        self.assertFalse(arm['yolo11s']['hit'])

    def test_no_file_substitution(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/'frames').mkdir()
            row = dict(file='a.jpg',sha=digest(b'one'))
            (root/'frames/a.jpg').write_bytes(b'one')
            self.assertEqual(detector.read(root,row),b'one')
            (root/'frames/a.jpg').write_bytes(b'two')
            self.assertRaises(ValueError,detector.read,root,row)


@skipUnless(all(os.getenv(k) for k in ('GA_TUBE_ROOT','GA_TUBE_SHORT','GA_TUBE_CONTROL','GA_TUBE_RESULT')),
            'Requires prior, already opened development sources')
class FrozenComparison(TestCase):
    def test_all_pinned_intervals(self):
        data = scores.compare(*(Path(os.environ[k]) for k in
                                ('GA_TUBE_RESULT','GA_TUBE_SHORT','GA_TUBE_CONTROL')))
        self.assertEqual(data['multiple'],283)
        all_results = data['stats']['all']['methods']
        self.assertEqual([all_results[m]['paired_aligned'] for m in scores.POLICIES],[34,35,33,33,34])
        self.assertEqual({x['paired_seconds'] for x in all_results.values()},{46200})
        self.assertEqual(all_results['all_window']['episodes'],10)
        self.assertEqual(all_results['temporal']['episodes'],4)
        self.assertFalse(data['acceptance'] or data['field_evidence'] or data['training'])
        with TemporaryDirectory() as tmp:
            target = Path(tmp)/'comparison.json'
            publish(target,data)
            self.assertEqual(digest(target.read_bytes()),
                             '5c9091688b744017a7e2d7c515d0dedb56ec61d8896a44d6a2e7e6e60e40940c')

    def test_existing_incident_ids(self):
        data = registry.cross_reference(Path(os.environ['GA_TUBE_ROOT']))
        self.assertEqual(data['accepted_independent_fires'],0)
        self.assertEqual(len({v['irwin'] for v in data['records']}),6)
        self.assertEqual([(v['incident'],h['pool']) for v in data['records'] for h in v['hits']],
                         [('Dragon Bravo','mtbs_catalog')])
        self.assertEqual([v['incident'] for v in data['records'] if v['status']=='unit_conflict'],
                         ['Windy Rock'])
