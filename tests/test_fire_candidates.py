"""Run with the same offline vision Python as the candidate replay."""
import hashlib
from pathlib import Path
import tempfile
from unittest import TestCase, SkipTest

try:
    import numpy as np
    import cv2
except ImportError as exc:
    raise SkipTest('requires local vision environment') from exc

from scripts import fire_bench
from scripts.fire_candidates import distinct, extras, predict
from scripts.fire_candidates_extract import read, select_boxes
from scripts.fire_candidates_report import evaluate


class PlumeCandidateTests(TestCase):
    def test_letterboxing_crop_offset_and_independent_targets(self):
        # 100 square after letterboxing a 100x50 crop; two peaks over A and one over B.
        values = np.asarray([[20,45,20,10,.8],[21,45,20,10,.78],[70,55,20,10,.71]],
                            dtype=np.float32).T[None]
        hits = select_boxes(values,(25,0,50,100,100,50,100,50,200,100))
        self.assertEqual(len(hits), 2)
        np.testing.assert_allclose(hits[0][1],[.55,.65,.65,.75])
        np.testing.assert_allclose(hits[1][1],[.8,.75,.9,.85])
        values[0,4,0] = np.nan
        with self.assertRaises(ValueError):
            select_boxes(values,(25,0,50,100,100,50,100,50,200,100))

    def test_small_region_needs_motion_not_static_repeats(self):
        area = [.2,.2,.25,.3]
        movement = np.full((80,80),6.)
        self.assertFalse(extras([[(.33,area)]],[],None))
        self.assertFalse(extras([[(.33,area)]],[(.32,area)],movement))
        self.assertFalse(extras([[(.08,area)], [], [(.09,area)]],[],movement))
        self.assertTrue(extras([[(.08,area)],[(.09,area)]],[],movement))
        self.assertFalse(extras([[(.08,area)],[(.09,area)]],[],movement*0))

    def test_no_duplicates_and_bounded_review_load(self):
        boxes = [[.1*k,.2,.1*k+.08,.28] for k in range(6)]
        candidates = [(2.,boxes[5])]+[(.7,b) for b in boxes]
        self.assertEqual(distinct(candidates),[boxes[5],*boxes[:2]])

    def test_separate_secondary_plume_does_not_replace_the_primary_alert(self):
        raw = cv2.imencode('.png', np.full((240,360,3),100,np.uint8))[1].tobytes()
        left, right = [.1,.2,.2,.3], [.5,.2,.6,.3]
        cache = dict(sha=hashlib.sha256(raw).hexdigest(),size=[360,240],
                     detections=[[(.75,left),(.55,right)],[(.95,right)]]+[[]]*6)
        result = predict(raw,cache,10,'test','north','east',[])
        self.assertEqual(result['primary'],[left])
        self.assertEqual(result['multi'],[left,right])
        self.assertEqual(result['temporal'],[left,right])

    def test_no_comparison_across_views_or_duplicate_images(self):
        rng = np.random.default_rng(58)
        base = rng.integers(0,170,size=(540,960,3),dtype=np.uint8)
        history = []
        def frame(img, stamp, view):
            raw = cv2.imencode('.png',img)[1].tobytes()
            cache = dict(sha=hashlib.sha256(raw).hexdigest(),size=[960,540],
                         detections=[[],[(.35,[.25,.25,.32,.30])]]+[[]]*6)
            if stamp == 10:
                cache['detections'][1] = []
            return predict(raw,cache,stamp,'test','north',view,history)['temporal']
        self.assertFalse(frame(base,10,'east'))
        changed = base.copy()
        changed[134:163,240:308] += 50
        self.assertFalse(frame(changed,20,'west'))
        self.assertTrue(frame(changed,20,'east'))
        self.assertFalse(frame(changed,30,'east'))

    def test_score_counts_events_without_counting_wrong_location_or_unlabelled_frames(self):
        wrong, right = [.6,.7,.8,.9], [.1,.2,.3,.4]
        def row(event, file, t, truth, boxes):
            return dict(file=file,fire_id=event,t=t,truth=truth,size=[100,100],
                        methods={'temporal':boxes})
        rows = [row('a','1',0,1,[wrong]),row('a','2',60,1,[wrong,right]),
                row('b','3',0,1,[right]),row('c','4',0,0,[wrong]),row('c','5',5,0,[right])]
        result = evaluate(rows,{'1':[10,20,30,40],'2':[10,20,30,40]})
        metric = result['methods']['temporal']
        self.assertEqual((result['positive']['events'],result['labelled']['events']),(2,1))
        self.assertEqual(metric['top1']['events'],0)
        self.assertEqual(metric['located'],dict(events=1,frames=1,early=1))
        self.assertEqual((metric['negative']['events'],metric['negative']['frames']),(1,2))

    def test_cache_rejects_corruption_and_frame_substitution(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/'img.json'
            row = {'sha':'img','detections':[]}
            digest = fire_bench.checksum(fire_bench.encode(row))
            fire_bench.save(file,dict(result=row,digest=digest))
            self.assertEqual(read(file),row)
            with self.assertRaises(ValueError):
                read(file.rename(file.with_name('other.json')))
            fire_bench.save(file,dict(result={**row,'detections':[1]},digest=digest))
            with self.assertRaises(ValueError):
                read(file)
