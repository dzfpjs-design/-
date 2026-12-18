"""Synthetic geometry tests. No weights, archives or inference sessions."""
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import TestCase, main, skipUnless

VISION = all(find_spec(name) for name in ('cv2', 'numpy', 'onnxruntime'))
if VISION:
    import numpy as np
    from scripts import fire_anonymous_geometry as geo
    from scripts import fire_anonymous_predict as predict, fire_anonymous_split as split


@skipUnless(VISION, 'Requires the ONNX vision runtime')
class AnonymousGeometryTests(TestCase):
    def test_exposure_shift_and_caption_do_not_disguise_same_background(self):
        view = np.tile(np.arange(640, dtype=np.uint16) // 4, (480, 1)).astype(np.uint8)
        brighter = view + 60
        brighter[:24] = 255
        brighter[:, -32:] = 0
        dev = split.describe(view)[None]
        other = np.stack([split.describe(brighter), split.describe(view[:, ::-1])])
        self.assertGreater(np.sqrt(np.mean((other[0] - dev[0])**2)), split.MAX_RMS)
        np.testing.assert_array_equal(split.compare(dev, other), [True, False])

    def test_low_texture_background_uses_inclusive_rms_limit(self):
        flat = np.full((1, 768), 80.)
        np.testing.assert_array_equal(split.compare(flat, np.vstack([flat+15, flat+16])), [True, False])

    @staticmethod
    def cases():
        peaks = np.array([[.25, .25, .75, .75, .5], [.25, .25, .75, .75, .49]])
        return peaks[:, None, :], peaks, peaks[:1, :4]

    def test_training_refuses_even_one_withheld_case_after_enough_matches(self):
        args = self.cases()
        cases = [(dict(edition='1.0'), *args)] * 30
        self.assertEqual(geo.fit(cases)['examples'], 30)
        with self.assertRaisesRegex(ValueError, 'Insufficient matched'):
            geo.fit(cases[:-1])
        with self.assertRaisesRegex(ValueError, 'Withheld'):
            geo.fit(cases + [(dict(edition='2.0'), *args)])

    @staticmethod
    def model(proposals, offset):
        n = len(geo.features(proposals[0, 0], 0, proposals))
        return dict(mean=np.zeros(n), spread=np.ones(n), weights=np.zeros((n, 4)), offset=offset)

    def test_refinement_cannot_promote_a_low_score_or_swap_primary(self):
        proposals, peaks, _ = self.cases()
        model = self.model(proposals, [0.] * 4)
        peaks[:, 4] = [.5, .99]
        self.assertEqual(geo.decision(proposals, peaks, model)['arm'], 0)
        peaks[0, 4] = np.nextafter(.5, 0.)
        self.assertEqual(geo.decision(proposals, peaks, model)['arm'], 1)
        peaks[1, 4] = .49
        self.assertIsNone(geo.decision(proposals, peaks, model))
        with self.assertRaisesRegex(ValueError, 'cannot create'):
            geo.adjust(peaks[0], 0, proposals, model)

    def test_motion_and_size_are_bounded_then_clipped_to_image(self):
        proposals, peaks, _ = self.cases()
        model = self.model(proposals, [-20., 20., 10., -10.])
        result = np.array(geo.adjust(peaks[0], 0, proposals, model)).reshape(2, 2)
        np.testing.assert_allclose(result.mean(0), [.4, .6])
        np.testing.assert_allclose(result[1]-result[0], .5*np.exp([.4, -.4]))
        peaks[0, :4] = [0., .7, .3, 1.]
        decision = geo.decision(proposals, peaks, model)
        self.assertEqual(decision['box'], [0., .7, .3, 1.])
        x, y, u, v = decision['refined']
        self.assertEqual((x, v), (0., 1.))
        self.assertTrue(0 < u < 1 and 0 < y < 1)

    def proposal(self, top):
        # 64 x 32 image in a 64 x 64 square. Rows 0..15 contain only padding.
        values = np.empty((1, 5, predict.TOP + 1), np.float32)
        values[0, :, :] = np.float32([32, 32, 16, 16, .6])[:, None]
        values[0, :, -1] = top
        stub = SimpleNamespace(size=64, name='image',
                               model=SimpleNamespace(run=lambda outputs, inputs: [values]))
        return predict.proposal(np.zeros((32, 64, 3), np.uint8), stub)

    def test_original_highest_score_is_mapped_to_unpadded_image(self):
        boxes, peak = self.proposal([16, 16, 16, 8, .95])
        np.testing.assert_allclose(peak, [.125, 0., .375, .125, .95])
        np.testing.assert_array_equal(peak, boxes[0])

    def test_peak_wholly_in_padding_does_not_promote_next_candidate(self):
        boxes, peak = self.proposal([16, 8, 16, 8, .95])
        np.testing.assert_allclose(boxes[0], [.375, .25, .625, .75, .6])
        np.testing.assert_array_equal(peak, np.zeros(5))
        self.assertIsNone(geo.decision(np.stack([boxes, boxes]), np.stack([peak, peak]), None))


if __name__ == '__main__':
    main()
