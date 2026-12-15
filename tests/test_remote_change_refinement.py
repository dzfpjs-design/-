"""Run locally in the vision environment, without any download."""
import unittest

try:
    import cv2
    import numpy as np
    import torch
except ModuleNotFoundError as exc:
    raise unittest.SkipTest("requires the local OpenCV, NumPy and Torch environment") from exc

from generic_agents.remote_change_refinement import SpatialChangeNet, SpatialReviewer


class RefinementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(124)
            cls.params = {k: v.numpy().copy() for k, v in SpatialChangeNet().state_dict().items()}
        # A high bias always requests a candidate before applying residual checks.
        cls.params["out.bias"][:] = 8
        cls.model = SpatialReviewer(cls.params, threshold=.5, min_region=36)

    def setUp(self):
        self.a = np.full((480, 480, 3), 64, np.uint8)
        self.b = self.a.copy()
        self.valid = np.ones(self.a.shape[:2], bool)

    def check_pair(self):
        return self.model.review(self.a, self.b, self.valid, domain="forest")

    def test_registered_frames_and_global_brightness_are_suppressed(self):
        result = self.check_pair()
        self.assertTrue(result.repeated_frame)
        self.assertFalse(result.mask.any())
        self.b += 8
        result = self.check_pair()
        self.assertFalse(result.repeated_frame)
        self.assertFalse(result.mask.any())

    def test_misalignment_control_excludes_missing_edge(self):
        self.a = np.random.default_rng(12).integers(10, 210, self.a.shape, dtype=np.uint8)
        self.b = np.roll(self.a, 1, axis=1)
        self.valid[:, 0] = False
        self.assertFalse(self.check_pair().mask.any())

    def test_common_mask_excludes_invalid_values_from_features(self):
        self.valid[:, :212] = False
        self.b[110:155, 208:242] = 160
        expected = self.check_pair()
        self.assertTrue(expected.mask[135, 225])
        self.assertFalse(expected.mask[~self.valid].any())
        self.assertTrue(np.isnan(expected.scores[~self.valid]).all())
        self.b[~self.valid] = 255
        actual = self.check_pair()
        np.testing.assert_array_equal(expected.scores, actual.scores)
        self.assertTrue((self.b[~self.valid] == 255).all())

    def test_region_size_filter_removes_small_residuals(self):
        self.b[90:94, 90:94] = 155
        model = SpatialReviewer(self.params, threshold=.5, min_region=100)
        result = model.review(self.a, self.b, self.valid, domain="forest")
        self.assertGreater(result.scores.max(), .5)
        self.assertFalse(result.mask.any())

    def test_domain_shape_and_common_mask_required(self):
        for image, valid, domain in [
            (self.b, self.valid, "urban"),
            (self.b[:-1], self.valid, "forest"),
            (self.b.astype(np.float32), self.valid, "forest"),
            (self.b, self.valid.astype(np.uint8), "forest"),
            (self.b, ~self.valid, "forest"),
        ]:
            with self.assertRaises(ValueError):
                self.model.review(self.a, image, valid, domain=domain)

    def test_invalid_params_and_calibration_fail_closed(self):
        for patch in [
            {"out.bias": np.asarray([np.nan], np.float32)},
            {"out.bias": np.zeros((2,), np.float32)},
            {"out.bias": np.zeros(1, np.float64)},
            {"first.1.running_var": np.full(16, -1, np.float32)},
            {"extra": np.zeros(2)},
        ]:
            with self.assertRaises(ValueError):
                SpatialReviewer({**self.params, **patch}, threshold=.5, min_region=36)
        for threshold, minimum in [(float("nan"), 3), (False, 10), (.5, 0), (.1, 480**2+1)]:
            with self.assertRaises(ValueError):
                SpatialReviewer(self.params, threshold=threshold, min_region=minimum)


if __name__ == "__main__":
    unittest.main()
