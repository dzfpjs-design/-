from importlib.util import find_spec
import unittest

from generic_agents.fire_visibility import inspect_frames, visibility_status

ML=all(find_spec(x) for x in ("cv2","torch","numpy"))
if ML:
    import torch
    import cv2
    import numpy as np
    from scripts import fire_focus_model as focus, fire_focus_scan as scan
    from scripts.fire_focus_crops import scale, region, channels
    from scripts.fire_focus_eval import attach, spans
    from scripts.fire_focus_train import calibration


class VisibilityTests(unittest.TestCase):
    def test_all_or_some_and_missing_legacy(self):
        blank={"visibility":"limited"}
        self.assertIsNone(visibility_status([{}]))
        self.assertEqual(visibility_status([blank,blank]),"limited")
        self.assertEqual(visibility_status([blank,{"visibility":"detail"}]),"partial")
        self.assertEqual(visibility_status([{"visibility":"unknown"}]),"unknown")
        self.assertIsNone(visibility_status([{"visibility":"detail"}]))

    def test_bad_thumbnail_never_drops_alarm(self):
        result=inspect_frames([dict(alarm=True,follow_up=True)],[(0,b"")])[0]
        self.assertEqual(result,dict(alarm=True,follow_up=True,visibility="unknown"))


@unittest.skipUnless(ML,"Requires offline vision environment")
class FocusTests(unittest.TestCase):
    def test_hazy_gradient_vs_texture_and_alarm_retained(self):
        gradient=np.tile(np.linspace(60,210,1024,dtype=np.uint8),(768,1))
        cv2.putText(gradient,"10:35:01",(25,50),0,1.2,255,3)
        noise=np.random.default_rng(7).integers(20,240,(768,1024),dtype=np.uint8)
        images=[cv2.imencode(".jpg",a)[1].tobytes() for a in (gradient,noise)]
        records=inspect_frames([dict(alarm=True),dict(alarm=False)],list(enumerate(images)))
        self.assertEqual([x["visibility"] for x in records],["limited","detail"])
        self.assertTrue(records[0]["alarm"])

    def test_frame_to_window_roundtrip(self):
        box=[0.,.94,.02,.996]
        rect=region(box)
        self.assertLess(rect[0],0)
        np.testing.assert_allclose(scale(scale(box,rect),rect,True),box)
        with self.assertRaises(ValueError):
            region([.1,0.,.1,.7])

    def test_local_views_do_not_use_future_frames(self):
        rows=[dict(group="A",stamp=t,size=[320,200],digest=str(t)) for t in range(0,4800,60)]
        # Reproduce reference indices on both sides of the 40-frame boundary.
        for prefix,start,seq in scan.chunks(rows):
            for i in range(start-prefix,len(seq)):
                links=scan.data.prior(seq,i)
                self.assertEqual(None if links is None else [prefix+j for j in links],
                                 scan.data.prior(rows,prefix+i))
                if links:
                    self.assertLess(max(links),i)

    def test_peak_suppression_and_training_gradient(self):
        output=torch.full((1,5,40,80),0.)
        output[0,0,20,20:22]=torch.tensor([3.,4.])
        output[0,0,20,33]=2.
        items=scan.peaks(output)[0]
        self.assertEqual([v["score"] for v in items[:2]],[4.,2.])
        target=torch.tensor([[.43,.46,.51,.59],[0.,0.,0.,0.]])
        logits=torch.zeros(2,5,requires_grad=True)
        loss=focus.objective(logits,target)
        loss.backward()
        self.assertTrue(torch.isfinite(logits.grad).all())
        self.assertEqual(float(logits.grad[1,1:].abs().sum()),0.)

    def test_temporal_channels_preserve_new_structure(self):
        before=np.full((112,112,3),100,dtype=np.uint8)
        now=before.copy()
        now[41:60,41:60]=135
        result=channels([now,before,before,before])
        self.assertEqual(result.shape,(112,112,12))
        self.assertGreater(result[51,51,6],128)
        self.assertEqual(result[3,3,6],128)

    def test_admission_limit_excludes_background_ties(self):
        b=[.42,.43,.56,.55]
        peak=dict(score=1.,box=b)
        records=[(dict(digest="a",t=-60,box=None),peak),(dict(digest="b",t=60,box=b),peak)]
        values=[[.5,.4,.4,.6,.6]]*2
        self.assertEqual(calibration(records,values)["alerts"],0)
        values[1]=[.55,.4,.4,.6,.6]
        self.assertEqual(calibration(records,values)["alerts"],1)

    def test_evaluation_alignment_and_preservation(self):
        base=dict(key="one",stamp=10,group="a",dual=[.1,.1,.2,.2])
        item=dict(base,local=[.7,.7,.9,.9])
        self.assertEqual(attach([item],[base])[0]["both"],base["dual"])
        with self.assertRaises(ValueError):
            attach([item],[dict(base,stamp=11)])
        timed=[dict(item,stamp=t) for t in [10,310,611]]
        timed.append(dict(item,stamp=611,group="b"))
        self.assertEqual([v["frames"] for v in spans(timed,"local")],[2,1,1])
