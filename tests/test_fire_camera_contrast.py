"""No application services or incident dispatch."""
import unittest

try:
    import numpy as np
    from PIL import Image
    from scripts.fire_camera_competition import compete
    from scripts.fire_camera_contrast import measure,score,contour_overlap
    from scripts.fire_camera_interval import interval,label,overlap
    from scripts.fire_camera_jpeg import encode
    from scripts.fire_camera_jpeg_score import compare
except ModuleNotFoundError as exc:
    if exc.name not in ('numpy','cv2','torch','PIL'):
        raise
    raise unittest.SkipTest('Requires isolated visual analysis environment') from exc


class Visibility(unittest.TestCase):
    def test_partial_pixels_and_image_boundary(self):
        a = Image.fromarray(np.full((6,6),35,dtype=np.uint8))
        for box in [(0.,0.,.35,.7),(.57,.63,1.,1.),(.33,.21,.673,.9)]:
            self.assertAlmostEqual(measure(a,box),0.)
        light = np.full((6,6),24,dtype=np.uint8)
        light[2:4,2:4] += 40
        self.assertAlmostEqual(measure(Image.fromarray(light),(2/6,2/6,4/6,4/6)),40.)
        # The half-pixel on either side contributes at proportional weight.
        self.assertAlmostEqual(measure(Image.fromarray(light),(1.5/6,1.5/6,4.5/6,4.5/6)),40*4/9)
        with self.assertRaises(ValueError):
            measure(a,(0,0,0,.6))

    def test_strict_past_and_no_predecessor(self):
        prior = [(i*60,np.array([1.,2.])) for i in range(-18,0)]
        now = (0,np.array([5.,-1.]))
        a = score(prior+[now],0)
        self.assertEqual(a['change'],[4.,-3.])
        self.assertEqual(a['maximum'],[0.,0.])
        self.assertEqual(a['backgrounds'],11)
        self.assertIsNone(score(prior+[now],-600)['change'])
        self.assertIsNone(score(prior[:-5]+[now],0)['maximum'])
        with self.assertRaises(ValueError):
            score(prior+[now,now],0)

    def test_competing_change_counts_only_disjoint_tiles(self):
        quiet = np.full((96,96),80,dtype=np.uint8)
        changed = quiet.copy()
        changed[8:16,8:16] = 120
        target = [8/96,8/96,16/96,16/96]
        one = compete([quiet]*3,changed,target)
        self.assertEqual(one['competing_tiles'],0)
        self.assertAlmostEqual(one['strongest'],40)
        changed[80:88,80:88] = 180
        self.assertGreaterEqual(compete([quiet]*3,changed,target)['competing_tiles'],1)

    def test_contours_and_boxes_are_not_interchangeable(self):
        value = dict(file='a',size=[10,10],box=[.1,.1,.9,.9])
        self.assertIsNone(contour_overlap({},value))
        self.assertAlmostEqual(contour_overlap({'a':[[3,3],[3,7],[7,7]]},value),.25)

    def test_never_credit_alert_at_different_location(self):
        sample = dict(box=[.5,.5,.75,.75],group='one')
        wrong = dict(cue=[0,0,.25,.25],alarm=True)
        match = dict(cue=sample['box'],alarm=False)
        items = [{'72':wrong,'92':match},{'72':match,'92':wrong}]
        result = compare(items,[sample,sample],range(2))
        self.assertEqual(result['lost'],[1])
        self.assertEqual(result['gained'],[0])
        self.assertEqual(result['scores']['72']['matches'],1)

    def test_labeled_observation_is_not_a_synthetic_clock(self):
        rows = [dict(clock=f'2024-01-31T14:{22+t//60:02}:{t%60:02}',elapsed_s=t,frames=dict(sha256=str(t)))
                for t in (0,7,16,23,31,37,46,53,60)]
        self.assertEqual(interval(rows),rows)
        rows[-1]['elapsed_s'] = 59
        with self.assertRaises(ValueError):
            interval(rows)
        with self.assertRaises(ValueError):
            interval(rows[:-1])

    def test_yolo_extent_and_jpeg_round_trip(self):
        self.assertEqual(label(b'1 0.5 0.5 0.5 0.5'),[.25,.25,.75,.75])
        with self.assertRaises(ValueError):
            label(b'1 0.5 0.5 -0.1 0.5')
        self.assertEqual(overlap(None,[0,0,1,1]),0)
        self.assertEqual(overlap([0,0,.5,1],[0,0,1,1]),.5)
        image = Image.new('RGB',(320,240))
        self.assertNotEqual(encode(image,72),encode(image,92))
