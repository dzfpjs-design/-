"""Regression cases for the center learner, independent of private archives."""
from importlib.util import find_spec
from pathlib import Path
from unittest import TestCase, skipUnless

VISION = all(find_spec(k) for k in ('torch','numpy','cv2'))
if VISION:
    import numpy as np
    from scripts import fire_dense_fit as fit, fire_dense_field as field, fire_feature_maps as maps


@skipUnless(VISION, 'Requires local training runtime')
class CenterTests(TestCase):
    def test_no_old_candidates_required_even_at_edges(self):
        rng = np.random.default_rng(72)
        pixels = np.zeros((54,160,160), dtype=np.float16)
        for x, y in ((0.,0.),(.99,.99),(.25,.75)):
            for _ in range(4):
                box = (x,y,x+.01,y+.01)
                _, t = fit.sample(('photo', pixels, (0,280,1280,720), 20, box),rng)
                idx = np.where(t[1] == 1.)
                self.assertEqual(len(idx[0]),1)
                self.assertEqual(t[0][idx].item(),1.)
                self.assertAlmostEqual(float(np.exp(t[4][idx].item())*48),12.8,places=4)
        _, t = fit.sample(('before',pixels,(0,280,1280,720),-500,None),rng)
        self.assertFalse(t[1:].any())
        with self.assertRaises(ValueError):
            fit.encode((0,0,1280,1280),(.8,.2,.7,.7))

    def test_decode_ignores_letterbox(self):
        y = np.zeros((5,160,160),dtype='f')
        y[0,0,7]=100
        y[0,80,80]=8
        p = fit.boxes(y,(0,280,1280,720))
        self.assertEqual(p['score'],8)
        np.testing.assert_allclose(p['box'], ((644-24)/1280,(364-24)/720,(644+24)/1280,(364+24)/720))
        y[1,80,80]=np.nan
        with self.assertRaises(ValueError):
            fit.boxes(y,(0,280,1280,720))

    def test_evaluation_images_cannot_enter_training(self):
        for role in (*field.INCIDENT,*field.SHIFT,*field.OLD,'external'):
            with self.assertRaisesRegex(ValueError,'Evaluation'):
                field.development(Path('.'),role)
        for refs in (['a','a','b'],['a','b','future'],['a','b','c']):
            rows = [dict(digest=k) for k in 'abcd']
            recs = {k:dict(geo=(0,0,80,80 if k!='c' else 64)) for k in 'abcd'}
            index = {k:dict(refs=refs if k=='d' else []) for k in recs}
            with self.assertRaisesRegex(ValueError,'history'):
                list(field.sequence(rows,Path('.'),index,recs))

    def test_past_differences_and_finite_activations(self):
        raw = np.zeros((maps.KEEP+5,maps.COUNT),dtype=np.float16)
        current=raw.copy()
        current[4,:]=4.
        result=field.field(current,[raw]*3)
        self.assertEqual(result.shape,(54,160,160))
        self.assertTrue(np.all(result[1]==4))
        self.assertTrue(np.all(result[4]==0))
        with self.assertRaises(ValueError):
            field.field(current,[raw]*2)
        current[4,0]=np.nan
        with self.assertRaises(ValueError):
            field.field(current,[raw]*3)
