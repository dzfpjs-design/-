"""Synthetic, local-only checks for three-frame pixel evidence and camera isolation."""

import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from scripts import fire_veil as veil
    from scripts import fire_veil_data as data
except ModuleNotFoundError as exc:
    if exc.name not in {"cv2", "numpy", "torch", "PIL"}:
        raise
    raise unittest.SkipTest("requires the local camera model runtime") from exc


def patches(count=1):
    inside = np.ones((count, veil.SIDE, veil.SIDE), dtype=bool)
    return np.full((4, *inside.shape, 4), 100.0, dtype=np.float32), inside


class LocalEvidence(unittest.TestCase):
    def test_center_pixel_changes_never_enter_ring_equations(self):
        stack, inside = patches()
        light = stack[..., 0]
        rng = np.random.default_rng(14)
        light[:] += rng.normal(0, 8, light.shape)
        with patch.object(np.linalg, "solve", wraps=np.linalg.solve) as solve:
            initial = veil.corrected(light, inside)
            light[0, 0, veil.CORE] += 24
            light[1:, 0, veil.CORE] -= 11
            changed = veil.corrected(light, inside)
            self.assertEqual(solve.call_count, 2)
            first, second = solve.call_args_list
            for a, b in zip(first.args, second.args, strict=True):
                np.testing.assert_array_equal(a, b)
        self.assertGreater(changed[0, 1], initial[0, 1])

    def test_alternate_outer_pixels_measure_noise_without_fitting_it(self):
        stack, inside = patches()
        light = stack[..., 0]
        light[0, 0, veil.CORE] += 12
        parity = np.indices(veil.CORE.shape).sum(axis=0) % 2
        clean = veil.corrected(light, inside)[0]
        light[0, 0, veil.RING & (parity == 1)] += 20
        noisy = veil.corrected(light, inside)[0]
        self.assertAlmostEqual(clean[1], 6.0, places=5)
        self.assertAlmostEqual(noisy[1], 12 / 22, places=5)
        self.assertEqual(clean[0], noisy[0])

    def test_flat_view_suppresses_global_brightness_but_preserves_local_changes(self):
        stack, inside = patches(4)
        stack[0, 1:, ..., :2] += 20
        stack[0, 2, veil.CORE, 0] += 16
        stack[0, 3, veil.CORE, 0] -= 16
        result = veil.compare(stack, inside)
        self.assertEqual(result.shape, (4, data.WIDTH))
        self.assertTrue(np.isfinite(result).all())
        np.testing.assert_array_equal(result[0], 0)
        self.assertEqual(result[1, 37], 0)
        np.testing.assert_array_equal(result[2:, 37], 1)
        np.testing.assert_allclose(result[1, :37], 0, atol=0.001)
        self.assertLess(abs(result[1, 38]), 0.001)
        self.assertLess(abs(result[1, 40]), 0.2)
        self.assertGreater(result[2, 40], 7)
        self.assertLess(result[3, 40], -7)

    def test_changed_saturation_at_constant_luminance_is_visible(self):
        image = np.full((32, 48, 3), 128, dtype=np.uint8)
        image[:, :24] = (50, 128, 158)
        ok, encoded = cv2.imencode(".png", image)
        self.assertTrue(ok)
        _, decoded = veil.decode(encoded.tobytes(), [48, 32])
        neutral = decoded[100, 800]
        colored = decoded[100, 100]
        self.assertEqual(neutral[0], colored[0])
        stack, inside = patches()
        stack[:] = neutral
        stack[0, 0, veil.CORE] = colored
        result = veil.compare(stack, inside)[0]
        self.assertEqual(result[0], 0)
        self.assertLess(result[24], 0)
        self.assertGreater(result[27], 0)
        with self.assertRaises(ValueError):
            veil.decode(encoded.tobytes(), [32, 48])

    def test_insufficient_ring_and_invalid_pixels_do_not_create_evidence(self):
        stack, inside = patches()
        stack[0, 0, veil.CORE] += 10
        inside[:, veil.RING] = False
        np.testing.assert_array_equal(veil.compare(stack, inside), 0)
        stack[0, 0, 0, 0] = np.nan
        with self.assertRaises(ValueError):
            veil.compare(stack, inside)

    def test_translation_samples_the_same_pixels_in_all_references(self):
        image = np.random.default_rng(3).integers(
            0, 255, size=(veil.scene.H, veil.scene.W, 4), dtype=np.uint8
        )
        old = np.roll(image, shift=(2, -3), axis=(0, 1))
        transform = np.float32([[1, 0, 3], [0, 1, -2]])
        views = [(None, image)] + [(None, old)] * 3
        boxes = [[0.45, 0.45, 0.55, 0.55], [0, 0, 0.03, 0.04]]
        with patch.dict(veil.MODES, {"corners": lambda *_: transform}):
            stack, inside = veil.samples(views, boxes, ["corners"] * 3)
        self.assertTrue(inside[0].all())
        self.assertFalse(inside[1].all())
        for historical in stack[1:]:
            np.testing.assert_array_equal(stack[0, inside], historical[inside])
        np.testing.assert_allclose(veil.compare(stack, inside), 0, atol=1e-6)

    def test_invalid_registration_or_missing_frame_is_not_an_identity_fallback(self):
        images = [(None, np.zeros((8, 8, 4), dtype=np.uint8))] * 4
        boxes = [[0.45, 0.45, 0.55, 0.55]]
        for invalid in (None, np.array([[1, 0.1, 0], [0, 1, 0]])):
            with patch.dict(veil.MODES, {"corners": lambda *_: invalid}):
                with self.assertRaises(ValueError):
                    veil.samples(images, boxes, ["corners"] * 3)
        with self.assertRaises(ValueError):
            veil.samples(images[:-1], boxes, ["corners"] * 3)


def observation(stamp, group="a", width=960):
    return dict(group=group, stamp=stamp, size=[width, 720])


EMPTY = ([], [], False)
CANDIDATES = [object()] * 20


def ready(*times):
    return list(times), ["corners"] * 3, True


class CameraHistory(unittest.TestCase):
    def test_interleaved_cameras_do_not_share_references(self):
        rows = [observation(t, g) for t in (0, 60, 120, 180) for g in ("a", "b")]
        meta = [EMPTY] * 6 + [ready(120, 60, 0)] * 2
        refs = data.sources(rows, meta, [[]] * 6 + [CANDIDATES] * 2)
        self.assertEqual(refs[6], [4, 2, 0])
        self.assertEqual(refs[7], [5, 3, 1])

    def test_resolution_change_or_clock_gap_requires_fresh_history(self):
        for last in (observation(271), observation(180, width=1080)):
            rows = [observation(t) for t in (0, 60, 120)] + [last]
            refs = data.sources(rows, [EMPTY] * 4, [[]] * 4)
            self.assertEqual(refs[3], [])
            with self.assertRaises(ValueError):
                data.sources(
                    rows, [EMPTY] * 3 + [ready(120, 60, 0)], [[]] * 3 + [CANDIDATES]
                )

    def test_invalid_clocks_or_incomplete_peaks_are_rejected(self):
        rows = [observation(t) for t in (0, 60, 120, 180)]
        for metadata, peaks in (
            (ready(120, 0, 60), CANDIDATES),
            (ready(120, 60, 0), CANDIDATES[:-1]),
            (ready(120, 60, 0), []),
            (([120, 60, 0], [], False), CANDIDATES),
        ):
            with self.assertRaises(ValueError):
                data.sources(rows, [EMPTY] * 3 + [metadata], [[]] * 3 + [peaks])
        with self.assertRaises(ValueError):
            data.sources(rows[:3] + [observation(120)], [EMPTY] * 4, [[]] * 4)

    def test_missing_alignment_cannot_be_used_and_stale_references_expire(self):
        rows = [observation(t) for t in (0, 100, 200, 300, 400, 500)]
        meta = [EMPTY] * 3 + [
            ([200, 100, 0], [], False),
            ready(300, 100, 0),
            ready(400, 200, 100),
        ]
        refs = data.sources(rows, meta, [[]] * 4 + [CANDIDATES] * 2)
        self.assertEqual(refs[3], [])
        self.assertEqual(refs[4], [3, 1, 0])
        self.assertEqual(refs[5], [4, 2, 1])
