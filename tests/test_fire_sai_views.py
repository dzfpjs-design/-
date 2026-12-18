"""Synthetic tensors only. Run with the CPU camera inference environment."""
from copy import deepcopy
import tempfile
import unittest
from pathlib import Path

from scripts.fire_sai_source import sha
from tests.test_fire_sai_score import A,B,FULL,LEFT,RIGHT,row

try:
    import cv2
    import numpy as np
    import onnxruntime
except ImportError:
    raise unittest.SkipTest('Requires local smoke inference dependencies')

from scripts.fire_sai_views import VIEWS, agree, keep, plan, project, rectangles
from scripts.fire_sai_view_score import evaluate, summarize, verify_views


class ViewTest(unittest.TestCase):
    def test_padding_clipping_and_translation(self):
        # Square 100 input, 120 x 60 crop in a 200 x 100 photo. Top 25 is padding.
        raw = np.array([[50,50,50,50,.75],[50,10,4,4,.8],[3,35,12,20,.4],
                        [55,52,50,50,.6],[25,50,10,5,.001]],float).T[None]
        rect = rectangles(200,100)[-1]
        self.assertEqual(rect,(80,40,120,60))
        got = project(raw,100,rect,(100,200,3))
        self.assertEqual(len(got),2)
        np.testing.assert_allclose(got[0][1],[.55,.4,.85,1])
        np.testing.assert_allclose(got[1][1],[.4,.4,.454,.64])
        for bad in (np.nan,np.inf,-.2,1.01):
            raw[0,4,0] = bad
            with self.assertRaises(ValueError):
                project(raw,100,rect,(100,200))
        with self.assertRaises(ValueError):
            project(raw,100,(81,40,120,60),(100,200))

    def test_alignment_is_by_score_not_label(self):
        small = [0.,0.,.5,.5]
        self.assertEqual(keep([[.2,LEFT],[.4,RIGHT],[.3,LEFT]]),[[.4,RIGHT],[.3,LEFT]])
        self.assertEqual(agree([[.2,FULL]],[[.05,small]])[0][1],FULL)
        self.assertFalse(agree([[.2,FULL]],[[.049,small]]))
        self.assertFalse(agree([[.199,FULL]],[[.199,small]]))
        self.assertFalse(agree([[.9,LEFT]],[[.9,RIGHT]]))
        self.assertEqual(agree([[.8,LEFT],[.4,RIGHT]],[[.5,RIGHT],[.1,LEFT]])[0][1],RIGHT)
        self.assertEqual(len(keep([[.7,[i/16,0,(i+1)/16,1]] for i in range(16)])),8)

    def packet(self):
        policy = plan()
        base = row(A, pixels=B,primary_box=LEFT,secondary_box=RIGHT,base=LEFT)
        sample = dict(sha=A,pixels=B,pin=sha(policy),us=dict.fromkeys(VIEWS,1),
                      views={m:[[[.5,LEFT],[.5,RIGHT]],[[.5,RIGHT]]] for m in VIEWS})
        return dict(pin=sha(policy),rows=[sample]),policy,[base]

    def test_rejects_mismatches(self):
        packet,policy,ref = self.packet()
        verify_views(packet,policy,ref)
        for fields in (dict(pin=''),dict(pixels=A),dict(sha=B),dict(us={}),
                       dict(views={}),dict(us=dict.fromkeys(VIEWS,True))):
            bad = deepcopy(packet)
            bad['rows'][0].update(fields)
            with self.assertRaises(ValueError):
                verify_views(bad,policy,ref)
        for item in ([True,LEFT],[float('nan'),LEFT],[.8,RIGHT],[.5,[0,0,0,0]]):
            bad = deepcopy(packet)
            bad['rows'][0]['views']['original'][0][0] = item
            with self.assertRaises(ValueError):
                verify_views(bad,policy,ref)
        with self.assertRaises(ValueError):
            verify_views(packet,policy+b'!',ref)
        with self.assertRaises(ValueError):
            verify_views(dict(packet,rows=packet['rows']*2),policy,ref*2)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out/'views.json').write_bytes(b'tampered')
            with self.assertRaisesRegex(ValueError,'fingerprint'):
                evaluate(out,out,A)

    def test_one_vote_per_image_and_no_relabeling_of_alarm(self):
        packet,_,ref = self.packet()
        sample = packet['rows'][0]
        stats = summarize([sample,dict(sample,sha=B)],
                          ref+[row(B,primary=.3,secondary=.1,alarm=False,base=None)],{A:[RIGHT],B:[]})
        all_rows = stats['groups']['all']
        primary = all_rows['original/primary']
        self.assertEqual((primary['selected_labeled'],primary['first_10'],primary['any_10']),(1,0,1))
        self.assertEqual(primary['selected_empty'],1)
        self.assertEqual(all_rows['alarm']['selected_labeled'],1)
        self.assertEqual(stats['groups']['without_alarm']['alarm']['labeled'],0)
        self.assertEqual(all_rows['review_only']['selected_empty'],0)
