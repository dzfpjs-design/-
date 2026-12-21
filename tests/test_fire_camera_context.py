"""Same-camera change experiments cannot grant permission to hide a smoke alarm."""
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_camera_context as camera, fire_camera_context_score as score
from scripts.fire_occurrence_source import verified_json


def vote(bright,fade):
    return dict(state='measured',bright_local=bright,fade_local=fade)


class HistoryTests(TestCase):
    def test_distinct_past_only_and_no_gap_bridge(self):
        rows = [dict(t=t,sha=v) for t,v in zip((0,60,80,100,111,120,121,242),'abcdedaf',strict=True)]
        self.assertEqual(camera.previous(rows,5),[4,2,1])
        self.assertEqual(camera.previous(rows,7),[])
        self.assertEqual(camera.previous(rows,0),[])
        rows[6]['t'] = 120
        with self.assertRaises(ValueError):
            camera.previous(rows,6)
        far = [dict(t=t,sha=str(t)) for t in (0,100,181)]
        self.assertEqual(camera.previous(far,2),[1])

    def test_missing_support_cannot_remove_a_response_or_invent_one(self):
        for mode in score.MODES:
            for state in ('cold','motion','texture','extent'):
                self.assertTrue(score.permit(dict(state=state),mode))
            self.assertFalse(score.permit(None,mode))
        self.assertTrue(score.permit(vote(False,True),'either'))
        self.assertFalse(score.permit(vote(False,True),'both'))
        with self.assertRaises(ValueError):
            score.permit(vote(True,True),'unknown')

    def test_stricter_filter_can_split_one_incident(self):
        result = score.controls(list(range(0,420,60)),[None]*3+[vote(True,v) for v in (True,False,False,True)])
        a,b = (result['episodes'][k] for k in ('baseline','both'))
        self.assertEqual(a['episodes'],[180])
        self.assertEqual(b['episodes'],[180,360])
        self.assertEqual(a['paired_s'],b['paired_s'])
        self.assertEqual(result['counts']['both'],2)

    def test_paired_not_net(self):
        def observation(first):
            return dict(early=False,in_window=first is not None,first=first,
                        paired=first is not None,paired_aligned=first is not None)
        samples = [dict(baseline=observation(a),either=observation(b),both=observation(b))
                   for a,b in [(2,None),(None,2),(1,2)]]
        m = score.transition(samples)['either']
        self.assertEqual([m[k] for k in ('paired_aligned','lost','gained','removed_first','lost_window')],
                         [2,1,1,2,1])

    def test_boundary_and_peers(self):
        self.assertFalse(camera.windows((500,720),[0,.05,.2,.3]))
        locations = camera.windows((500,720),[.3,.2,.4,.3])
        self.assertGreater(len(locations),4)
        for i,(x,y,w,h) in enumerate(locations):
            self.assertEqual((y,w,h),locations[0][1:])
            for other in locations[:i]:
                self.assertGreater(abs(other[0]-x),w)


@skipUnless(find_spec('numpy') and find_spec('cv2'),'local camera runtime')
class GeometryTests(TestCase):
    def test_global_exposure_and_local_texture(self):
        import numpy as np
        old = np.tile([100.,20.],(3,10,1))
        old[:,1,0] = 210.
        peers = camera.choose(old)
        self.assertNotIn(1,peers)
        self.assertEqual(len(peers),7)
        new = old[0]+np.array([25.,-5.])
        global_change = camera.change(old,new,peers)
        self.assertFalse(global_change['bright_local'] or global_change['fade_local'])
        new[0] = [130.,12.]
        local = camera.change(old,new,peers)
        self.assertTrue(local['bright_local'] and local['fade_local'])
        self.assertEqual(peers,camera.choose(old))
        self.assertFalse(camera.choose(old*0))

    def test_camera_motion_requires_distributed_support(self):
        import numpy as np
        rng = np.random.default_rng(83)
        image = rng.integers(0,256,(500,800),dtype=np.uint8)
        self.assertIsNotNone(camera.align(image,image))
        self.assertIsNone(camera.align(image,np.roll(image,12,axis=0)))
        local = np.zeros_like(image)
        local[100:400,340:455] = image[100:400,340:455]
        self.assertIsNone(camera.align(local,local))


@skipUnless(os.getenv('GA_FIRE_CONTEXT_RECHECK'),'requires the four frozen development directories')
class PairedTests(TestCase):
    def test_rebuild_from_immutable_files(self):
        folder = Path(os.environ['GA_FIRE_CONTEXT_RECHECK'])
        expected = verified_json(folder/'score.json','ea61363c8b64c9d67c5e7aa9af353220731846ed4553b2de249f144e6361d9f9')
        value = score.evaluate(folder/'features',*(Path(os.environ[k]) for k in ('D81','Z79','D82')))
        self.assertEqual(value,expected)
        self.assertFalse(value['acceptance'] or value['field_evidence'] or value['training'])
        totals = value['summary']
        for arm,base in [('temporal',41),('track',33)]:
            self.assertEqual(totals[arm]['overall']['baseline']['paired_aligned'],base)
            for item in totals[arm]['negative'].values():
                self.assertEqual((item['seconds'],item['evaluated']),(46200,776))
        self.assertEqual(totals['bounded']['baseline']['count'],53)
