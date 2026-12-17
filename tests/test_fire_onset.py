"""No archive or compute devices required for these causal invariants."""
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

AVAILABLE=bool(find_spec('numpy') and find_spec('cv2'))
if AVAILABLE:
    import numpy as np
    from scripts.fire_onset import lock, references, regions, scan
    from scripts.fire_onset_rank import iou, top
    from scripts.fire_onset_score import metrics


@unittest.skipUnless(AVAILABLE,'Smoke runtime required')
class OnsetTests(unittest.TestCase):
    def test_camera_clock_repetition_and_missing_references(self):
        def row(t,**kw):
            return dict(dict(stamp=t,digest=str(t),site='A',group='A-east',size=[10,10]),**kw)
        items=[row(0),row(60,digest='again'),row(120,digest='again'),row(180,size=[2,3]),
               row(301),row(360),row(420),row(480)]
        old=references(items[:-1])
        self.assertEqual(old[420],[360,301,120,0])
        self.assertEqual(old[420],references(items)[420])
        for item in [row(0),row(-1),row(60,group='A-west'),row(120,site='B')]:
            with self.assertRaises(ValueError):
                references([row(0),item])

    def test_no_response_on_history_gap(self):
        self.assertEqual(scan(None,[None]*3,[]),('history',[]))
        self.assertIsNone(top(dict(choices=[]),{})['box'])

    def test_spatial_support_rejects_recurring_changes(self):
        gray=np.full((768,1024),125,np.uint8)
        frame=(gray,None,np.repeat(gray[:,:,None],3,axis=2))
        box=[500/1024,372/768,524/1024,396/768]
        item=dict(box=box,features=[0.]*18)
        diff=np.zeros(gray.shape,np.float32)
        diff[372:396,500:524]=8.
        def strength(values):
            result=regions(frame,values,[item])[0]
            self.assertEqual(result['box'],box)
            self.assertTrue(np.isfinite(result['features']).all())
            return result['features'][41]
        self.assertGreater(strength([diff]*4),.75)
        self.assertEqual(strength([diff,-diff,diff,-diff]),0)

    def test_true_onset_is_per_view_and_does_not_reward_misplaced_boxes(self):
        b=[0.,0.,.3,.3]
        self.assertEqual(iou(None,b),0)
        rows=[dict(group='a',t=-60,box_status='pre_onset',dual=None,combined=b,box=None),
              dict(group='a',t=0,box_status='omitted',dual=None,combined=b,box=None)]
        for group,t,box in [('a',60,b),('a',61,b),('b',0,[.4,.4,.5,.5]),('b',61,b)]:
            rows.append(dict(group=group,t=t,box_status='annotated',dual=None,combined=box,box=b))
        report=metrics(rows,'combined')
        self.assertEqual((report['first'],report['found'],report['early_wrong_boxes']),(1,2,1))
        self.assertEqual(report['added_prior'],1)

    def test_restart_does_not_replace_frozen_decisions(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'lock'
            lock(path,dict(cutoff=.99))
            lock(path,dict(cutoff=.99))
            with self.assertRaises(ValueError):
                lock(path,dict(cutoff=.98))
