"""Offline geometric checks. No field images, detector weights, network or database."""
import unittest

try:
    import numpy as np
    from scripts.fire_native_frames import blocks
    from scripts.fire_native_views import COUNT,project,verify,windows
    from scripts.fire_native_coverage import burden,covered,geometry,select,summarize
except ModuleNotFoundError as exc:
    if exc.name not in ('cv2','torch','numpy'):
        raise
    raise unittest.SkipTest('Requires the isolated vision environment') from exc


class NativeCoverage(unittest.TestCase):
    def test_overlapping_windows_cover_corners_and_center_of_odd_shape(self):
        for h,w in ((721,1279),(1536,2048),(2048,3072)):
            areas = np.zeros((h,w),np.uint8)
            for x,y,r,b in windows(h,w):
                areas[y:b,x:r] += 1
            self.assertEqual(areas.min(),1)
            self.assertEqual(areas[h//2,w//2],4)

    def test_coordinate_mapping_and_scores_preserved(self):
        tile = np.array([[[0.,0.,1.,1.,.314],[.25,.25,.75,.75,.44]]])
        mapped = project(tile,(100,150,300,250),400,500)
        np.testing.assert_allclose(mapped[0,0],[.2,.375,.6,.625,.314])
        np.testing.assert_allclose(mapped[0,1],[.3,.4375,.5,.5625,.44])
        np.testing.assert_array_equal(tile[...,4],mapped[...,4])
        self.assertEqual(tile[0,0,0],0)
        with self.assertRaises(ValueError):
            project(tile,(-1,20,21,30),400,500)

    def test_both_models_must_support_the_same_place(self):
        views = np.zeros((4,2,2,5))
        views[0,0,0] = [.1,.1,.2,.2,.21]
        views[3,1,0] = [.8,.8,.9,.9,.77]
        self.assertIsNone(select(views)['paired'])
        views[2,1,1] = [.1,.1,.2,.2,.06]
        chosen = select(views)
        self.assertEqual(chosen['paired'],[.1,.1,.2,.2])
        self.assertEqual(chosen['strong'],[.8,.8,.9,.9])

    def test_reject_background_and_zero_area(self):
        bank = np.array([[[[0,0,1,1,.99]],[[.5,.2,.5,.7,.85]]]])
        self.assertEqual(select(bank),{'strong':None,'paired':None})

    def test_equal_budget_not_inflated_by_tiles(self):
        target = [.25,.1,.29,.2]
        bank = np.zeros((4,2,COUNT,5))
        bank[2,1,COUNT//4,:4] = target
        self.assertEqual(geometry(bank,target),dict(full=True,equal=False))
        self.assertEqual(select(bank),dict(strong=None,paired=None))

    def test_five_minute_counts_are_view_specific(self):
        rows = [dict(group=key,stamp=stamp,weak=key=='b')
                for key,stamp in [('a',601),('a',0),('b',90),('a',300)]]
        self.assertEqual(burden(rows),dict(runs=3,novel=3,added=4))

    def test_existing_alerts_are_not_extra_coverage(self):
        box = [.1,.1,.2,.2]
        candidates = [dict(available=False,choices={'x':{'strong':box,'paired':box}},box=box,
                           possible={'x':dict(full=True,equal=True)},group='a')]
        a = summarize(candidates,['x'])['views']['x']
        self.assertEqual(a['strong']['added'],0)
        self.assertEqual(a['paired']['matched'],0)
        self.assertEqual(a['equal'],1)
        self.assertFalse(covered(None,box))
        self.assertTrue(covered(box,box))

    def test_incomplete_block_and_cross_frame_replay(self):
        items = list(blocks(list(range(49))))
        self.assertEqual([(file,len(rows)) for file,rows in items],
                         [('0000.json',24),('0024.json',24),('0048.json',1)])
        info = dict(policy='fixed',proof='pin',keys=['x','y'])
        self.assertEqual(verify(info,'timeline','fixed','pin',['x','y']),(2,11,2,COUNT,5))
        with self.assertRaises(ValueError):
            verify(info,'timeline','fixed','pin',['y','x'])
        with self.assertRaises(ValueError):
            verify(info,'days','fixed','wrong',['x','y'])
