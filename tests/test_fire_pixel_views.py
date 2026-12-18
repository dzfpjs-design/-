"""Geometry and reproducibility of whole-sensor vs windowed inference."""
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless

READY = all(find_spec(m) for m in ('cv2','numpy','PIL','onnxruntime'))
if READY:
    import numpy as np
    from scripts import fire_pixel_views as views, fire_pixel_results as score
    from scripts.fire_onset import read, fingerprint


@skipUnless(READY,'Needs the ONNX vision environment')
class PixelViews(TestCase):
    def test_windows_leave_no_unobserved_strips(self):
        for width in (1024,1025,1536,2048,3072):
            xs = views.origins(width)
            self.assertEqual((xs[0],xs[-1]),(0,width-1024))
            self.assertTrue(all(0 < b-a <= 768 for a,b in zip(xs,xs[1:])))
        with self.assertRaises(ValueError):
            views.origins(1023)

    def test_shifted_window_keeps_native_pixel_geometry_and_removes_duplicates(self):
        raw = np.zeros((1,5,21504),dtype=np.float32)
        raw[0,:,0] = (90,120,20,40,.625)
        raw[0,:,1] = (90,120,20,40,.6)
        same = views.unproject(raw,(0,0,1024,1024),(1024,1024))
        self.assertEqual(same,views.engine.choose(raw))
        offset = views.unproject(raw,(100,300,1024,1024),(2048,1536))
        self.assertEqual(offset,[[.625,[180/2048,400/1536,200/2048,440/1536]]])
        self.assertEqual(views.combine([offset,[[.5,offset[0][1]]]]),offset)

    def test_raw_bottom_padding_cannot_create_a_detection(self):
        raw = np.zeros((1,5,21*50*38),dtype=np.float32)
        raw[0,:,0] = (800,1210,50,8,.9)
        raw[0,:,1] = (800,1200,50,16,.5)
        hits = views.unproject(raw,(0,0,1600,1216),(1600,1200))
        self.assertEqual(hits,[[.5,[775/1600,1192/1200,825/1600,1.]]])
        with self.assertRaises(ValueError):
            views.unproject(raw[:,:,1:],(0,0,1600,1216),(1600,1200))
        raw[0,1,0]=np.nan
        with self.assertRaises(ValueError):
            views.unproject(raw,(0,0,1600,1216),(1600,1200))

    def test_first_alert_is_not_any_candidate_or_arbitrary_time(self):
        target=[.1,.2,.3,.4]
        proposals=[[.9,[.5,.5,.6,.6]],[.5,target]]
        self.assertFalse(score.locates(proposals[:1],[target],.5))
        self.assertTrue(score.locates(proposals,[target],.5))
        self.assertFalse(score.locates(proposals,[target],.51))
        self.assertFalse(score.locates(proposals,[],.5))

    @skipUnless(os.getenv('GA_PIXEL_ROOT'),'Requires private camera archive')
    def test_locked_windows_rescore(self):
        root = Path(os.environ['GA_PIXEL_ROOT']).resolve()
        result = read(root/views.STUDY/'evaluation.json',
                      '9cbb723eeecec4d10d84ff30a93c7514aad28dcb1dcfec2d8ea493b09cb85773')
        self.assertEqual(result['code'],fingerprint(Path(score.__file__).read_bytes()))
        scores, limits = score.archive(root)
        events, controls = score.join(root)
        for method in score.METHODS:
            for cut in limits:
                reference = result['records'][f'{method}-{cut}']
                self.assertEqual(score.history(scores,events,controls,method,cut),reference['results'])
                self.assertEqual(score.three_sites(root,scores,method,cut),reference['sites'])
