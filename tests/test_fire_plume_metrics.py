"""Keep localization, alert timing and added workload separate."""
import json
from importlib.util import find_spec
import unittest

READY = all(find_spec(k) for k in ('cv2','numpy','PIL'))
if READY:
    from scripts.fire_plume_metrics import evaluate


BOX = [0, 0, .5, .5]
MISS = [.5, .5, 1, 1]


def row(index, seconds, group='view', *, base=None, cue=None, truth=None):
    return dict(key=f'{index:064x}', group=group, stamp=1000+seconds, t=seconds,
                kind='pre_onset' if seconds < 0 else 'annotated' if truth else 'missing_annotation',
                truth=truth or [], base=base, cue=cue)


def guesses(rows, boxes):
    return {r['key']: {'trial': b} for r,b in zip(rows,boxes,strict=True)}


@unittest.skipUnless(READY,'Requires the local vision runtime')
class PlumeMetrics(unittest.TestCase):
    def test_clock_cutoff_pre_onset_and_unmarked_frames(self):
        rows = [row(1,-60), row(2,0,truth=[BOX]), row(3,60,'limit',truth=[BOX]),
                row(4,59,'early',truth=[MISS,BOX]), row(5,1,'missing'), row(6,180,'late',truth=[BOX])]
        out = evaluate(rows,[],{'early'},guesses(rows,[BOX]*6))
        json.dumps(out,allow_nan=False)
        denom = out['denominators']
        self.assertEqual((denom['early_groups'],denom['before_60_groups'],denom['marked_groups']),(3,2,4))
        trial = out['combined']['trial']
        self.assertEqual((trial['early_hits'],trial['strict'],trial['prior'],trial['hits']),(3,1,1,4))
        self.assertEqual((trial['silent_hits'],trial['silent_gain']),(1,['early']))
        self.assertEqual(trial['strict_groups'],['early'])
        self.assertEqual(trial['early_seconds']['limit'],60)

    def test_base_keeps_priority_and_center_is_not_iou(self):
        rows = [row(1,0,base=MISS,truth=[BOX]), row(2,0,'other',cue=BOX,truth=[BOX])]
        out = evaluate(rows,[],set(),guesses(rows,[BOX,[.1,.1,.2,.2]]))
        trial = out['candidates']['trial']
        self.assertEqual((trial['early_hits'],trial['center_hits']),(1,2))
        self.assertEqual(out['combined']['trial']['early_hits'],0)
        self.assertEqual(out['cue']['early_hits'],1)
        self.assertEqual(out['base']['early_hits'],0)

    def test_bridged_base_episodes_do_not_cancel_a_new_episode(self):
        rows = [row(1,0,base=BOX),row(2,300),row(3,600,base=BOX),row(4,901),row(5,901,'second')]
        out = evaluate([],rows,set(),guesses(rows,[None,BOX,None,BOX,BOX]))
        stats = out['combined']['trial']
        day = stats['per_day']['view']
        self.assertEqual(day['spans'],out['base']['per_day']['view']['spans'])
        self.assertEqual((day['new_spans'],day['added_spans'],day['distant_spans']),(1,2,1))
        self.assertEqual((stats['new_spans'],stats['daily_hints'],stats['spans']),(2,5,3))
        self.assertEqual(out['candidates']['trial']['daily_hints'],3)

    def test_rejects_incomplete_duplicate_and_invalid_boxes(self):
        rows = [row(1,0),row(2,60)]
        valid = guesses(rows,[None,BOX])
        with self.assertRaises(ValueError):
            evaluate(rows,rows,set(),valid)
        bad = [guesses(rows[:1],[None]), {**valid,'extra':{'trial':BOX}},
               {**valid, rows[0]['key']:{'alternate':BOX}}]
        bad += [guesses(rows,[None,box]) for box in ([0,0,.5], [0,0,True,1],
                [0,0,float('nan'),1], [0,0,1,1.01], [0,.5,.5,.5], [.7,0,.5,1])]
        for item in bad:
            with self.assertRaises(ValueError):
                evaluate(rows,[],set(),item)
