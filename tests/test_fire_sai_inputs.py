"""Controlled checks for the held-out image import, trial integrity and scoring."""
from hashlib import sha1, sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.fire_sai_source import plan, verify, store
from scripts.fire_sai_overlap import compare, external, RED_OVERLAY
from scripts.fire_sai_results import breakdown, truth_for, annotations
from tests.test_fire_sai_score import A, B, C, D, FULL, LEFT, RIGHT, row


def digest(data):
    return sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


class Split(unittest.TestCase):
    def test_training_overlap_excluded_and_non_unique_validation_rejected(self):
        files=[('data/train/images/1.jpg',None,9,A)]
        for name,code in [('4.jpg',A),('A.jpeg',B),('S (1).jpg',C)]:
            files.extend([('data/val/images/'+name,None,9,code),
                          ('data/val/labels/'+Path(name).stem+'.txt',digest(b''),0,None)])
        self.assertEqual([item['sha'] for item in plan(files)],[B,C])
        with self.assertRaises(ValueError):
            plan(files+files[-2:])
        with self.assertRaises(ValueError):
            plan(files+[('data/val/images/../other.jpg',None,1,D)])

    def test_empty_label_must_be_official_empty_blob(self):
        self.assertTrue(verify(b'',0,digest(b'')))
        self.assertFalse(verify(b'',0,digest(b'box')))
        self.assertFalse(verify(b'photo',4,sha256(b'photo').hexdigest()))
        empty=dict(sha=A,size=0,oid=digest(b''))
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            file=root/'labels'/(A+'.txt')
            with self.assertRaises(FileNotFoundError):
                truth_for(root,[empty])
            store(file,b'')
            self.assertEqual(truth_for(root,[empty]),{A:[]})
            with self.assertRaises(ValueError):
                truth_for(root,[empty,empty])
            with self.assertRaises(ValueError):
                store(file,b'changed')
            file.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                truth_for(root,[empty])

    def test_validate_localized_truth_and_class(self):
        self.assertEqual(annotations(b'0 0.25 0.5 0.5 1\n0 0.75 0.5 0.5 1\n'),[LEFT,RIGHT])
        for bad in (b'\n',b'html',b'1 .5 .5 1 1',b'0 .5 .5 -1 1',b'0 .5 .5 1 nan',b'0 .8 .5 .6 .2'):
            with self.assertRaises(ValueError):
                annotations(bad)

    def test_candidate_threshold_and_pixel_repeats_are_explicit(self):
        rows=[row(k,pixels=p,us=[10000,20000],candidate=.5,candidate_box=LEFT)
              for k,p in ((A,A),(B,A),(C,B))]
        result=breakdown(rows,{A:[RIGHT],B:[],C:[FULL]})
        self.assertEqual(result['pixel_duplicate_files'],2)
        self.assertEqual(result['unique_pixels_only']['images'],1)
        self.assertEqual(result['methods']['candidate'],dict(
            positive_triggered=2,iou_10=1,iou_50=1,empty_triggered=1))
        del rows[-1]['candidate']
        with self.assertRaises(ValueError):
            breakdown(rows,{A:[RIGHT],B:[],C:[FULL]})

    def test_two_on_one_image_is_not_two_correct_locations(self):
        report=compare([({0,1},{0}),({2},{2}),({1,2},set())])
        self.assertEqual(report['methods']['any'],dict(trigger=3,location=2))
        self.assertEqual(report['methods']['two'],dict(trigger=2,location=1))
        self.assertEqual(report['methods']['two_localized']['location'],0)
        with self.assertRaises(ValueError):
            compare([({0},{2})])

    def test_burned_in_overlay_is_only_removed_from_secondary_count(self):
        rows=[row(k,candidate=.8,candidate_box=FULL) for k in (A,B,RED_OVERLAY)]
        report=external(rows,{A:[],B:[FULL],RED_OVERLAY:[[0,0,.01,.02]]})
        self.assertEqual(report['positive']['images'],2)
        self.assertEqual(report['empty']['images'],1)
        self.assertEqual(report['largest_box_through_0.02']['images'],1)
        self.assertEqual(report['remove_confirmed_overlay']['images'],1)
