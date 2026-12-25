"""Order, source binding and alert preservation for the opened-metadata experiment."""
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest

from scripts import fire_swap_check as swap


class Swap(unittest.TestCase):
    def test_swapped_output_cannot_veto_or_move_an_existing_signal(self):
        original = [.1,.12,.3,.24]
        supplement = [.2,.35,.4,.5]
        for delta in (-1,0,1,None):
            self.assertEqual(swap.decision(original,supplement,delta),original)
            self.assertIsNone(swap.decision(None,None,delta))
        self.assertEqual(swap.decision(None,supplement,.01),supplement)
        self.assertIsNone(swap.decision(None,supplement,0))
        self.assertIsNone(swap.decision(None,supplement,-.01))

    def test_no_future_duplicate_or_mixed_view(self):
        frames = [dict(digest=str(i),stamp=100+i,group='a',size=[800,600]) for i in range(6)]
        self.assertEqual(swap.history_indices(frames,4,[3,2,0]),[4,3,2,0])
        for links in ([3,2,2],[3,2,-1],[5,2,1],[2,3,1],[3,2]):
            with self.assertRaises(ValueError):
                swap.history_indices(frames,4,links)
        for item in (dict(stamp=104),dict(group='b'),dict(digest='4'),dict(size=[800,410])):
            with self.assertRaises(ValueError):
                swap.history_indices([*frames[:3],dict(frames[3],**item),*frames[4:]],4,[3,2,0])

    def test_replay_must_match_location_score_and_decision(self):
        src = [.1,.2,.15,.4]
        dst = [.12,.21,.18,.41]
        winner = dict(original=src,box=dst,score=.9)
        merge = dict(box=dst,score=.9)
        peak = dict(box=src)
        self.assertEqual(swap.compare_prediction(peak,winner,merge,.8),(0,0))
        for source,result,limit in [(dict(box=dst),merge,.8),(peak,None,.8),
                                    (peak,dict(merge,score=.91),.8),(peak,dict(merge,box=src),.8),
                                    (peak,merge,.9)]:
            with self.assertRaises(ValueError):
                swap.compare_prediction(source,winner,result,limit)

    @unittest.skipUnless(os.getenv('GA_SWAP_REPLAY'),'Needs local four-frame swap replay receipts')
    def test_observed_forward_control_and_metrics(self):
        root = Path(os.environ['GA_SWAP_REPLAY'])
        def read(name,expected):
            raw = (root/(name+'.json')).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),expected)
            return json.loads(raw)
        result = read('result',os.environ['GA_SWAP_RECEIPT'])
        plan = read('plan',result['plan'])
        self.assertFalse(plan['training'] or plan['acceptance'] or plan['field_evidence'])
        self.assertEqual(plan['code']['fire_swap_check.py'],sha256(Path(swap.__file__).read_bytes()).hexdigest())
        predictions = read('predictions',result['predictions'])
        control = predictions['controls']
        proof = read('forward',predictions['forward'])
        self.assertEqual(proof['inputs'],swap.INPUTS)
        self.assertEqual(proof['forecasts'],swap.FORECASTS)
        self.assertEqual(proof['rule'],swap.RULE)
        self.assertEqual(len(control),252)
        self.assertEqual(len(proof['rows']),len(control))
        for item in proof['rows']:
            self.assertLessEqual(max(item['score_error'],item['edge_error']),swap.EPS)
            self.assertEqual(len(set([item['key'],*item['refs']])),4)
            row = control[item['key']]
            self.assertEqual(row['delta'],item['forward']-row['swapped'])
        records = [r for part in swap.PARTS for r in predictions['streams'][part]]
        self.assertEqual(len(records),4767)
        self.assertEqual({r['key'] for r in records if r['plain'] and not r['dual']},set(control))
        for row in records:
            delta = control.get(row['key'],{}).get('delta')
            self.assertEqual(row['swap'],swap.decision(row['dual'],row['plain'],delta))
        parts = result['parts']
        for key,totals in [('dual',(1,20,25,1,53)),('plain',(5,31,68,1,72)),('swap',(5,31,57,2,71))]:
            for field,value in zip(('early_hit','hit','prior','first_prompt_early'),totals[:4],strict=True):
                self.assertEqual(sum(parts[p][key][field] for p in swap.PARTS[:3]),value)
            self.assertEqual(sum(parts[p][key]['frames'] for p in swap.PARTS[3:]),totals[-1])
