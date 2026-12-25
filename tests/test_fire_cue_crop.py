"""Synthetic geometry and scoring checks, independent of the fire image archives."""
from importlib.util import find_spec
from unittest import TestCase, skipUnless

from generic_agents.fire_cue_crop import eligible, recheck
from scripts.fire_cue_replay import count


class CuePolicy(TestCase):
    def test_only_existing_small_auxiliary_doubts(self):
        box = [.1, .1, .2, .2]
        self.assertTrue(eligible(.499, .5, box))
        for p, q, b in [(.5, .8, box), (.2, .499, box), (.1, .8, [0,0,.5,.5]),
                        (.1, .8, None), (True, .9, box), (float('nan'), .7, box)]:
            self.assertFalse(eligible(p, q, b))
        self.assertFalse(eligible(.1, .7, box, .8))

    def test_sampling_starts_never_counted_as_independent_fires(self):
        totals = count([dict(primary=p) for p in (.1, .6, .2)], {0, 2}, [[0,1], [1,2], [2]])
        self.assertEqual(dict(totals), dict(starts=3, primary=2, new=1, earlier=1))


@skipUnless(find_spec('numpy') and find_spec('cv2'), 'Requires the local detector runtime')
class CueGeometry(TestCase):
    def test_clamped_offset_and_score_validation(self):
        import numpy as np
        frame = np.arange(80*120*3, dtype=np.uint8).reshape(80, 120, 3)
        original = frame.copy()
        anchor = [.85, .85, 1., 1.]

        def detector(image):
            self.assertEqual(image.shape, (60, 90, 3))
            return .5, [.8, .8, 1., 1.]

        result = recheck(frame, anchor, detector)
        self.assertTrue(result['confirmed'])
        np.testing.assert_allclose(result['box'], anchor)
        np.testing.assert_array_equal(frame, original)
        for score, box in [(.49,[.8,.8,1.,1.]), (.99,[0,0,.2,.2]), (.99,None)]:
            self.assertFalse(recheck(frame, anchor, lambda _: (score, box))['confirmed'])
        with self.assertRaises(ValueError):
            recheck(frame, anchor, lambda _: (float('nan'), None))

    def test_odd_frame_size_and_original_coordinates(self):
        import numpy as np
        frame = np.zeros((81, 123, 3), dtype=np.uint8)
        result = recheck(frame, [.45,.45,.55,.55], lambda _: (.61,[.43,.43,.57,.57]))
        self.assertTrue(result['confirmed'])
        np.testing.assert_allclose(result['box'], [(16+92*x)/123 if i%2==0 else (10+61*x)/81
                                                   for i,x in enumerate([.43,.43,.57,.57])])
        with self.assertRaises(ValueError):
            recheck(frame, [0,0,1,1], lambda _: (.99,[.1,.1,.2,.2]))
