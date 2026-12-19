"""Camera geometry and archive independence. No images, network, database or dispatch."""
import unittest

try:
    import numpy as np
    from scripts.fire_archive_groups import check_unique, conflicts, groups
    from scripts.fire_camera_band import fold,rectangles,restore
    from scripts.fire_camera_band_score import inside
    from scripts.fire_camera_resolution import convert,regions
except ModuleNotFoundError as exc:
    if exc.name not in ('numpy','cv2','torch'):
        raise
    raise unittest.SkipTest('Requires isolated visual analysis environment') from exc


class Band(unittest.TestCase):
    def test_original_pixels_are_unchanged_even_for_odd_dimensions(self):
        h,w = 511,909
        image = np.arange(h*w,dtype=np.uint32).reshape(h,w)
        result = fold(image)
        self.assertEqual(result.shape[0],result.shape[1])
        for i,(x,y,b,a) in enumerate(rectangles(h,w)):
            np.testing.assert_array_equal(result[i*a:(i+1)*a],image[y:y+a,x:x+b])
        self.assertEqual(result[0,0]%w,0)
        self.assertEqual(result[-1,-1]%w,w-1)

    def test_inverse_geometry_and_seam_rejection(self):
        h,w = 2048,3072
        predictions = np.array([[.3,(i+.3)/3,.6,(i+.7)/3,.86] for i in range(3)])
        out = restore(predictions,h,w)
        for box,(x,y,width,height) in zip(out,rectangles(h,w),strict=True):
            expected = [(x+.3*width)/w,(y+.3*height)/h,(x+.6*width)/w,(y+.7*height)/h,.86]
            np.testing.assert_allclose(box,expected)
            self.assertTrue(inside((w,h),box))
        invalid = np.array([[0,.31,.5,.35,.9],[.1,.4,.5,.662,.8],[.5,.8,.5,.9,.8]])
        self.assertFalse(restore(invalid,h,w).any())
        self.assertFalse(inside((w,h),[.5,.05,.8,.12]))

    def test_zoom_covers_entire_scene_without_guessing_an_event_position(self):
        coverage = np.zeros((721,1279),dtype=np.uint8)
        for x,y,r,b in regions(*coverage.shape,3):
            coverage[y:b,x:r] += 1
        self.assertEqual(coverage.min(),1)
        self.assertEqual(coverage.max(),4)
        self.assertEqual(list(regions(721,1279,1)),[(0,0,1279,721)])
        cells = np.array([[640,639.5,640,320.5,.9],[640,64,222,32,.1]],np.float32)
        actual = convert(cells,1280,1000,501)
        np.testing.assert_allclose(actual[0],[.25,.25,.75,.75,.9])
        self.assertEqual(actual[1,3],0)

    def test_only_supported_landscape_input(self):
        for shape in ((109,130),(520,510),(200,1000)):
            with self.assertRaises(ValueError):
                rectangles(*shape)
        with self.assertRaises(ValueError):
            restore(np.array([[0,.2,.5,.25,np.nan]]),720,1080)


class Separation(unittest.TestCase):
    def fake(self,name,station,day,t,lat):
        return dict(irwin=name,official_id='id'+name,station=station,stem='s'+name,
                    sha256='p'+name,clock='c'+name,reported=t,day=day,lat=lat,lon=-117.,
                    acceptance=False,field_evidence=False,hold=[],first_visible=None,visible_smoke=None)

    def test_distinct_identifiers_do_not_override_spatial_dependency(self):
        rows = [self.fake('a','west','1',0,33),self.fake('b','west','1',1,35),
                self.fake('c','east','2',23*3600,35.02),self.fake('d','hill','3',45*3600,35.05),
                self.fake('e','hill','4',366*86400,35)]
        check_unique(rows)
        pairs = conflicts(rows)
        groups_by_id = groups(rows,pairs)
        self.assertEqual(groups_by_id,dict(a='1',b='1',c='1',d='1',e='4'))
        self.assertEqual(groups_by_id,groups(list(reversed(rows)),list(reversed(pairs))))

    def test_matching_station_names_are_not_required_for_a_review_flag(self):
        rows = [self.fake('x','A','day',0,36),self.fake('y','B','day',3600,36.12)]
        self.assertIn('nearby_half_day',conflicts(rows)[0]['reasons'])
        self.assertEqual(len(set(groups(rows,[]).values())),1)

    def test_duplicate_media_and_preclassified_input_rejected(self):
        left = self.fake('x','A','day',0,36)
        right = self.fake('y','B','another',86400,35)
        for field in ('irwin','official_id','stem','clock','sha256'):
            with self.assertRaises(ValueError):
                check_unique([left,{**right,field:left[field]}])
        for bad in (dict(field_evidence=True),dict(first_visible=0),dict(visible_smoke=False),dict(hold=['late'])):
            with self.assertRaises(ValueError):
                check_unique([{**left,**bad}])
