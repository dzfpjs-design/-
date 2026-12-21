"""No camera stream, no training and no workspace writes."""
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from scripts import fire_skyline_replay as sky
from scripts import fire_skyline_replay_score as scoring

BOX = [.4,.3,.6,.5]
ROOT = os.getenv('GA_FIRE_SKYLINE_ROOT')
OUT = os.getenv('GA_FIRE_SKYLINE_OUTPUT')


class SkylineTests(TestCase):
    def test_keep_current_alarm_or_review_without_sky_model(self):
        for alarm in (True, False):
            r = dict(alarm=alarm,base=BOX,joint=BOX,weak=None)
            self.assertEqual(sky.decide(r,None)['boxes'],[BOX]*5)
        with self.assertRaises(ValueError):
            sky.decide(dict(alarm=True,base=None,joint=BOX,weak=BOX),[192]*384)

    def test_unsupported_geometry_contributes_no_extra_hint(self):
        r = dict(alarm=False,base=None,joint=BOX,weak=BOX)
        self.assertEqual(sky.decide(r,[192]*384)['boxes'],[None,BOX,BOX,BOX,BOX])
        for skyline in ([None]*384,[171]*384,[214]*384):
            self.assertEqual(sky.decide(r,skyline)['boxes'],[None,BOX,None,BOX,None])
        self.assertIsNone(sky.nearby(BOX,[None]*192+[192]*2+[None]*190))
        self.assertAlmostEqual(sky.nearby(BOX,[None]*192+[192]*3+[None]*189),0.)

    def test_primary_priority_and_small_box(self):
        other = [.2,.3,.35,.5]
        self.assertEqual(sky.candidate([(.2,BOX),(.5,other)]),BOX)
        self.assertEqual(sky.candidate([(.3,[0,0,1,1]),(.5,other)]),other)
        self.assertIsNone(sky.candidate([(.19,BOX),(.49,other)]))
        with self.assertRaises(ValueError):
            sky.candidate([(.3,[0,0,2,1]),(.5,other)])

    @skipUnless(find_spec('cv2') and find_spec('numpy'),'Skyline image dependencies')
    def test_sky_must_reach_top_and_not_fill_entire_frame(self):
        import numpy as np
        grid = np.zeros((384,384),np.float32)
        grid[320:350]=1.
        self.assertEqual(sky.skyline(grid),[None]*384)
        grid[:192]=.5
        self.assertEqual(sky.skyline(grid),[192]*384)
        self.assertEqual(sky.skyline(np.ones_like(grid)),[None]*384)
        grid[0,0]=float('nan')
        with self.assertRaises(ValueError):
            sky.skyline(grid)

    def test_changed_weight_or_input_is_rejected(self):
        with TemporaryDirectory() as d:
            path = Path(d)/'raw'
            path.write_bytes(b'corrupt')
            with self.assertRaises(ValueError):
                sky.read(path,'0'*64)

    @skipUnless(ROOT and OUT, 'Requires private opened archive')
    def test_exact_development_replay_and_original_model(self):
        root,out = Path(ROOT),Path(OUT)
        result = scoring.compare(root,out)
        self.assertEqual(result,sky.load(out/'comparison.json',
            '74b669a0075e0770e2f5085fabef2dd9bd247eb1932a12f5208e769e88fccf0d'))
        self.assertEqual(result['all']['totals']['joint_sky']['hit'],84)
        self.assertEqual(result['hard']['metrics']['weak_sky']['additional'],78)
        raw = sky.load(out/'predictions.json',scoring.OUTPUT)
        sky.setup(out)
        inputs = sky.records(root)
        for k in sorted(raw['curves'])[::73]:
            self.assertEqual(sky.run((k,inputs[k]['file'])),(k,raw['curves'][k]))
        self.assertEqual(len(raw['curves']),261)

    @skipUnless(ROOT and OUT and find_spec('torch'), 'Requires private archive and contrast runtime')
    def test_identical_camera_additions_and_publisher_controls(self):
        from scripts import fire_skyline_replay_controls as companion
        out = Path(OUT)
        result = companion.evaluate(Path(ROOT),out)
        self.assertEqual(result,sky.load(out/'joint-controls.json',
            'dfdd1a4fc6f88375f221c6c38c8cf243d1e29e025cef2e71ac9c85a0bcdda31e'))
        self.assertEqual(result['hard']['metrics']['joint']['additional'],27)
        self.assertEqual(result['hard']['metrics']['joint_sky']['additional'],9)
        self.assertEqual(result['same_view_hard']['metrics']['joint_sky']['additional'],7)
