"""Synthetic-only checks. Run with python -m unittest tests.test_fire_signature_train."""
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

TRAIN = all(find_spec(name) for name in ('cv2', 'numpy', 'PIL', 'torch'))
if TRAIN:
    import numpy as np
    from scripts import fire_signature_train as fit


@skipUnless(TRAIN, 'Requires native training runtime')
class SignatureTrainingTests(TestCase):
    def setUp(self):
        self.box = np.float32([[.375, .375], [.625, .625]])
        self.core = np.float32([[.375, .375], [.625, .375], [.375, .625]])
        self.donor = np.full((224, 224, 6), 80, np.uint8)
        self.donor[84:140, 84:140, 0] = 130
        self.scene = np.empty_like(self.donor)
        self.scene[:] = [140, 141, 142, 143, 144, 145]

    def test_protocol_rejects_replay_overlap_by_day_image_or_camera_time(self):
        original = dict(group='20250101_FIRE_camA', digest='first', stamp=1)
        other = dict(group='20250102_FIRE_camB', digest='second', stamp=2)
        for shared in (dict(group='20250101_FIRE_camB'), dict(digest='first'),
                       dict(group='20250102_FIRE_camA', stamp=1)):
            records = {'train': ([original], []), 'timeline': ([other | shared], [])}
            with (
                self.subTest(shared=shared),
                patch.object(fit.old, 'DEV', ('train',)),
                patch.object(fit.old.tiles.replay, 'PARTS', ('timeline',)),
                patch.object(fit.old, 'sha', return_value='index'),
                patch.object(fit.old.clips, 'read', side_effect=lambda root, part: records[part]),
            ):
                with self.assertRaisesRegex(ValueError, 'Shared data'):
                    fit.protocol(Path('unused'), 'cpu')
        with self.assertRaisesRegex(ValueError, 'No reference data'):
            fit.old.labeled(Path('unused'), 'timeline')

    def test_signature_rejects_static_texture_global_brightness_and_faint_noise(self):
        frames = self.donor.copy()
        frames[:, :, 2:4] = frames[:, :, :1]
        frames[:, :, 0] += 18
        frames[84:140, 84:140, 0] += 3
        self.assertIsNone(fit.signature(frames, self.box, None))
        self.assertIsNone(fit.signature(self.donor, np.float32([[0, 0], [1, 1]]), None))
        with self.assertRaisesRegex(ValueError, 'Invalid training box'):
            fit.signature(self.donor, self.box[::-1], None)

    def test_only_local_change_inside_the_selected_shape_survives(self):
        before = self.donor.copy()
        full = fit.signature(self.donor, self.box, None)
        partial = fit.signature(self.donor, self.box, self.core)
        self.assertGreater(partial[96, 96], 40)
        self.assertLess(partial[129, 129], 1)
        self.assertGreater(full[129, 129], 40)
        self.assertEqual(full[20, 20], 0)
        shifted = self.donor.copy()
        shifted[:, :, 0] += 20
        shifted[:, :, [1, 4, 5]] = 250
        np.testing.assert_allclose(fit.signature(shifted, self.box, None), full)
        np.testing.assert_array_equal(self.donor, before)

    def test_transfer_scales_about_center_preserves_history_and_clips_without_wrap(self):
        change = np.zeros(self.scene.shape[:2], dtype=np.float32)
        change[84:140, 84:140] = 40
        self.scene[:, :, 4:] = 250
        scene, delta = self.scene.copy(), change.copy()
        result = fit.transplant(self.scene, change, .5, .75)
        self.assertFalse(np.shares_memory(result, self.scene))
        np.testing.assert_array_equal(self.scene, scene)
        np.testing.assert_array_equal(change, delta)
        np.testing.assert_array_equal(result[:, :, 1:4], scene[:, :, 1:4])
        expected = scene.copy()
        expected[98:126, 98:126, 0] = 170
        expected[98:126, 98:126, 4:] = 255
        np.testing.assert_array_equal(result, expected)
        np.testing.assert_allclose(fit.resize(self.box, .5) * 224, [[98, 98], [126, 126]])
        np.testing.assert_allclose(fit.resize(self.core, .5) * 224, [[98, 98], [126, 98], [98, 126]])
        self.assertIsNone(fit.resize(None, .5))

    def test_transfer_fails_closed_for_malformed_inputs(self):
        delta = np.zeros(self.scene.shape[:2], np.float32)
        for shape, ratio, strength in ((delta[:-1], .5, 1), (delta, .2, 1), (delta, 1.1, 1),
                                       (delta, .5, 0), (delta, .5, 1.3), (delta + np.nan, .5, 1)):
            with self.assertRaisesRegex(ValueError, 'Invalid transfer'):
                fit.transplant(self.scene, shape, ratio, strength)
        with self.assertRaisesRegex(ValueError, 'Invalid transfer'):
            fit.transplant(self.scene[:, :, :5], delta, .5, 1)

    def draw(self, pools):
        source = SimpleNamespace(pools=pools, counts={key: len(val) for key, val in pools.items()})
        with patch.object(fit.old, 'Draw', return_value=source):
            return fit.Draw(Path('unused'))

    def test_only_centered_early_in_range_donors_can_supply_changes(self):
        with self.assertRaisesRegex(ValueError, 'Off-centre'):
            self.draw({'early': [(self.donor, self.box + .05, None)]})
        invalid = [(self.donor, fit.resize(self.box, factor), None) for factor in (.15, 2.)]
        with self.assertRaisesRegex(ValueError, 'Missing early'):
            self.draw({'early': invalid, 'late': [(self.donor, self.box, None)]})

    def test_same_seed_keeps_geometry_and_non_donors_identical_across_arms(self):
        for original in (self.donor, self.scene, self.box, self.core):
            original.setflags(write=False)
        pools = {}
        for name in fit.old.DRAW:
            if name in ('hard', 'background'):
                pools[name] = [(self.scene, None, None)]
            else:
                pools[name] = [(self.donor, self.box, self.core if name.endswith('_core') else None)]
        draw = self.draw(pools)
        self.assertEqual(draw.counts['eligible'], 2)
        x, edges, masks = draw.batch(123, 'scales')
        changed, other_edges, other_masks = draw.batch(123, 'transfer')
        np.testing.assert_array_equal(edges, other_edges)
        np.testing.assert_array_equal(masks, other_masks)
        names = [key for key, count in fit.old.DRAW.items() for _ in range(count)]
        early = np.array([name.startswith('early') for name in names])
        self.assertTrue(np.any(x[early] != changed[early]))
        np.testing.assert_array_equal(x[~early], changed[~early])
        background = np.array([name in ('hard', 'background') for name in names])
        self.assertFalse(edges[background].any() or masks[background].any())
        self.assertTrue(np.all(masks[early].sum(axis=(1, 2)) > 0))
        with self.assertRaisesRegex(ValueError, 'Unknown training method'):
            draw.batch(123, 'unknown')


if __name__ == '__main__':
    main()
