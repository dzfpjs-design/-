"""Run with unittest in the local vision environment, without any model download."""
import unittest

try:
    import cv2
    import numpy as np
except ModuleNotFoundError as exc:
    raise unittest.SkipTest('requires the local NumPy and OpenCV vision environment') from exc

from generic_agents.remote_change_candidate import Calibration, review_pair


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.a = np.full((240, 304, 3), 60, np.uint8)
        self.b = self.a.copy()
        self.b[180:212, 246:278] = 180
        self.valid = np.ones(self.a.shape[:2], dtype=bool)
        self.profile = Calibration('test_rgb', (1, 3, 5), .5, 10)
        # A tiny known network scores positive red-channel increases only.
        self.model = dict(mu=np.zeros(92, np.float32), sigma=np.ones(92, np.float32))
        for n, (width, height) in enumerate(((92, 32), (32, 16), (16, 1))):
            weight = np.zeros((width, height), np.float32)
            weight[10 if n == 0 else 0, 0] = 10 if n == 2 else 1
            self.model[f'w{n}'] = weight
            self.model[f'b{n}'] = np.zeros(height, np.float32)
        self.model['b2'][0] = -2

    def score(self, image, domain='test_rgb'):
        return review_pair(self.a, image, self.valid, params=self.model,
                           calibration=self.profile, domain=domain)

    def test_extent_crosses_both_block_seams(self):
        out = self.score(self.b)
        self.assertFalse(out.repeated_frame)
        self.assertTrue(np.array_equal(out.mask, self.a[:, :, 0] != self.b[:, :, 0]))
        self.assertTrue(np.all(out.scores[out.mask] > .5))
        # Depend on a 3x3 local mean instead of the bare center pixel.
        self.model['w0'][10, 0] = 0
        self.model['w0'][30, 0] = 1
        feature = self.score(self.b)
        self.assertAlmostEqual(float(feature.scores[191, 255]), float(feature.scores[195, 261]), places=5)
        self.assertTrue(np.all(feature.mask[187:198, 250:267]))

    def test_masked_values_do_not_leak_into_features_or_scores(self):
        self.valid[182:196, 249:272] = False
        before = self.score(self.b)
        self.b[~self.valid] = 255
        self.a[~self.valid] = 0
        after = self.score(self.b)
        self.assertTrue(np.array_equal(before.scores, after.scores, equal_nan=True))
        self.assertFalse(after.mask[~self.valid].any())
        self.assertTrue(np.isnan(after.scores[~self.valid]).all())
        self.valid[:] = False
        with self.assertRaises(ValueError):
            self.score(self.b)

    def test_supported_drift_is_not_evidence_of_change(self):
        # Even a model which predicts everything must not flag a repeated frame.
        self.model['b2'][0] = 1
        self.a = np.random.default_rng(29).integers(20, 200, self.a.shape, dtype=np.uint8)
        same = self.score(self.a)
        self.assertTrue(same.repeated_frame)
        self.assertFalse(same.mask.any())
        self.assertFalse(self.score(self.a + 8).mask.any())
        shifted = np.roll(self.a, 1, axis=1)
        self.valid[:, 0] = False
        self.assertFalse(self.score(shifted).mask[:, 2:].any())

    def test_malformed_calibration_and_unexpected_arrays_are_refused(self):
        for invalid in [self.b[::-1, :-1], self.b.astype('float32'), self.b[:, :, 0]]:
            with self.assertRaises(ValueError):
                self.score(invalid)
        with self.assertRaises(ValueError):
            self.score(self.b, 'other_sensor')
        for invalid in [np.zeros(92, np.float32), np.full(92, np.nan, np.float32),
                        np.ones((92, 1), np.float32), np.ones(92, object)]:
            self.model['sigma'] = invalid
            with self.assertRaises(ValueError):
                self.score(self.b)

    def test_a_short_isolated_response_is_removed(self):
        self.profile = Calibration('test_rgb', (1, 3, 5), .5, 1025)
        self.assertFalse(self.score(self.b).mask.any())


if __name__ == '__main__':
    unittest.main()
