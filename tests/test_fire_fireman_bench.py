"""Frame-only diagnostics. No model, image, network, or workstation calls."""
import json
import os
from pathlib import Path
from unittest import TestCase,skipUnless

from scripts import fire_fireman_bench as bench, fire_fireman_source as source, fire_fireman_view as view

LEFT = [.125,.25,.375,.50]
RIGHT = [.625,.25,.875,.50]


class FrameScoring(TestCase):
    def setUp(self):
        self.rows,self.items = [],[]
        for stream,start in bench.FIRST.items():
            for n in range(start-16,start+48):
                sha = bench.digest([stream,n])
                self.rows.append(dict(stream=stream,frame=n,first_smoke=start,smoke=n>=start,
                                      fire=n>=start+20,boxes=[LEFT] if n>=start+2 else [],sha256=sha))
                self.items.append(dict(meta=[stream,n,sha],
                                       heads={k:dict(score=0.,box=None) for k in bench.LIMIT}))

    def score(self):
        return bench.report(self.rows,self.items)['train_013']['methods']

    def test_first_box_uses_acquisition_order(self):
        result = bench.report(self.rows[::-1],self.items)
        self.assertEqual(result['train_013']['first_box'],190)
        self.assertEqual(result['val_003']['first_box'],178)

    def test_recover_input_order_but_never_reassign_a_prediction(self):
        self.assertEqual(bench.ordered(self.rows[::-1]),self.rows)
        for invalid in (self.rows[:-1],[self.rows[0]]+self.rows[:-1]):
            with self.assertRaises(ValueError):
                bench.ordered(invalid)
        for invalid in (self.items[:-1],self.items[::-1]):
            with self.assertRaises(ValueError):
                bench.report(self.rows,invalid)
        self.items[0]['meta'][2] = '0'*64
        with self.assertRaises(ValueError):
            self.score()

    def test_uncertain_lead_in_or_inconsistent_label_rejected(self):
        for index,change in [(0,dict(smoke=True)),(0,dict(fire=True)),(0,dict(boxes=[LEFT])),
                             (16,dict(smoke=False)),(16,dict(smoke=1)),(18,dict(boxes=[[0,0,0,0]]))]:
            rows = self.rows.copy()
            rows[index] = dict(rows[index],**change)
            with self.assertRaises(ValueError):
                bench.ordered(rows)

    def test_positive_without_box_is_not_a_negative_or_a_position_match(self):
        for i,box in [(13,LEFT),(16,LEFT),(18,RIGHT),(19,LEFT)]:
            self.items[i]['heads']['y11n'] = dict(score=.5,box=box)
        stats = self.score()['y11n']
        self.assertEqual(stats,dict(lead_in=1,smoke_frames=3,first_smoke_response=188,
                                    responded_without_box=1,located_frames=1,first_located=191))

    def test_minimum_overlap_and_per_model_cutoffs(self):
        self.rows[18]['boxes'] = [RIGHT,LEFT]
        half = [.125,.25,.25,.50]
        for name,limit in bench.LIMIT.items():
            self.items[18]['heads'][name] = dict(score=limit,box=half)
            self.items[19]['heads'][name] = dict(score=limit-1e-6,box=LEFT)
        stats = self.score()
        for name in bench.LIMIT:
            self.assertEqual((stats[name]['located_frames'],stats[name]['first_located']),(1,190))
        self.items[18]['heads']['rt']['box'] = None
        with self.assertRaises(ValueError):
            self.score()

    def test_two_aligned_consecutive_responses_credit_only_the_latter(self):
        for i,box in [(18,LEFT),(20,LEFT),(21,RIGHT),(22,LEFT),(23,LEFT)]:
            self.items[i]['heads']['y11n'] = dict(score=.8,box=box)
        stats = self.score()
        self.assertEqual(stats['y11n']['first_located'],190)
        pair = stats['adjacent_primary']
        self.assertEqual((pair['first_located'],pair['first_smoke_response'],pair['located_frames']),
                         (195,195,1))

    @skipUnless(os.getenv('GA_FIREMAN_ROOT'),'Requires the local opened transition and score receipts')
    def test_recompute_viewer_scores_from_immutable_receipts(self):
        root = Path(os.environ['GA_FIREMAN_ROOT']).resolve()
        out = root.parent/'transitions'
        def read(path,pin):
            return json.loads(bench.rt.verified(path,pin))
        rows = bench.ordered(read(root/'frames.json',source.REPORT)['rows'])
        score = read(out/'score.json',view.SCORES)
        plan = read(out/'plan.json',score['plan'])
        predictions = read(out/'predictions.json',score['outputs'])
        self.assertEqual(plan['source'],source.REPORT)
        self.assertEqual(plan['limits'],bench.LIMIT)
        self.assertEqual(plan['clock'],'frame_only')
        self.assertFalse(plan['acceptance'] or plan['training'] or plan['field_evidence'] or score['acceptance'])
        self.assertEqual(predictions['plan'],score['plan'])
        self.assertEqual(bench.report(rows,predictions['items']),score['results'])
