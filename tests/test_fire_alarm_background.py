"""Image-space background diagnostics cannot assert incident identity or alter alerts."""
from dataclasses import replace
from importlib.util import find_spec
from unittest import TestCase, skipUnless
from unittest.mock import patch

if find_spec("cv2") and find_spec("numpy"):
    import cv2
    import numpy as np
    from scripts import fire_alarm_background as bg


@skipUnless(find_spec("cv2") and find_spec("numpy"), "OpenCV required for offline camera diagnostics")
class AlarmBackgroundTests(TestCase):
    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(37)
        noise = rng.integers(25, 250, (360, 640), dtype=np.uint8)
        scene = cv2.GaussianBlur(noise, (3,3), .65)
        cls.views = []
        for i in range(3):
            shift = 3*i
            raw = cv2.imencode(".png", np.roll(scene, shift, axis=1))[1].tobytes()
            region = [.2+shift/640, .32, .29+shift/640, .39]
            cls.views.append(bg.features("opened", i, 500*i, raw, region))

    def test_motion_compensation_without_treating_the_plume_as_background(self):
        result = bg.compare(self.views, 500)
        self.assertEqual(result["position"], "consistent_image_location")
        self.assertGreater(result["endpoint_iou"], .95)
        self.assertEqual(result["fixed"]["position"], "unresolved")
        for v in self.views:
            x, y = (v.points / v.shape).T
            left, top, right, bottom = v.box
            self.assertFalse(np.any((x >= left) & (x <= right) & (y >= top) & (y <= bottom)))

    def test_distinct_windows_and_missing_or_overwide_locations(self):
        a,b,c = self.views
        for box, expected in (([.67,.32,.76,.39], "separated_image_locations"),
                              (None, "unresolved"), ([0,0,.8,.8], "unresolved")):
            result = bg.compare([a,b,replace(c,box=box)],500)
            self.assertEqual(result["position"], expected)

    def test_ending_at_first_point_is_not_continuous_support(self):
        a,b,c = self.views
        result = bg.compare([a,replace(b, box=[.7,.6,.8,.7]),c], 500)
        self.assertEqual(result["position"], "unresolved")

    def test_clock_wrap_duplicate_and_changed_source_are_rejected_before_matching(self):
        a,b,c = self.views
        self.assertFalse(bg.ordered([157,33], [157,33],1000))
        for seq in ([a,b], [a,b,replace(c,index=0)], [a,b,replace(c,tick=45)],
                    [a,b,replace(c,tick=1001)], [a,b,replace(c,digest=a.digest)],
                    [a,b,replace(c,source="another")]):
            with patch.object(bg,"register",side_effect=AssertionError):
                self.assertEqual(bg.compare(seq,500)["position"],"unresolved")

    def test_endpoints_alone_cannot_override_missing_middle_background_or_chain_drift(self):
        a,b,c = self.views
        empty = replace(b,points=np.empty((0,2)))
        self.assertEqual(bg.compare([a,empty,c],500)["reason"],"background_unverified")
        moved = np.eye(3)
        moved[0,2] = 8
        stats = dict(motion_q90_px=8.,reason="consistent")
        with patch.object(bg,"register",side_effect=[(np.eye(3),stats),(moved,stats),(moved,stats)]):
            out = bg.compare(self.views,500)
            self.assertEqual(out["reason"],"drift")
            self.assertEqual(out["corner_error_px"],16.)

    def test_broken_images_and_invalid_boxes_fail_closed(self):
        with self.assertRaises(ValueError):
            bg.features("camera",0,0,b"damaged",None)
        raw = cv2.imencode(".png",np.full((96,96),120,np.uint8))[1].tobytes()
        with self.assertRaises(ValueError):
            bg.features("camera",0,0,raw,[.5,.3,.2,.7])
