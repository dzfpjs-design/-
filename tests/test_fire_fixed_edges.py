"""Fixed background under moving foreground, via the JPEG and temporal worker."""
import importlib.util
import json
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tests import test_fire_backdrop as backdrop


@skipUnless(importlib.util.find_spec('cv2'), 'Requires the smoke processor runtime')
class MovingForeground(TestCase):
    def setUp(self):
        import numpy as np

        self.camera = backdrop.Background()
        self.camera.setUp()
        # Force keypoint churn even on repeated pixels. Edge matching still
        # sees the actual JPEG, through the same serialization as the worker.
        matcher = patch('generic_agents.fire_backdrop._matches', return_value=[])
        matcher.start()
        self.addCleanup(matcher.stop)
        self.photos = self.camera.scenes
        self.random = np.random.default_rng(967)
        self.photos.extend((np.roll(self.photos[0], 25, axis=1), self.photos[0].copy()))
        self.photos[3][40:200, 60:260] = 90

    def sample(self, tick, scene=0, moving=True):
        if moving:
            self.photos[scene][99:135, 54:254] = self.random.integers(
                0, 256, (36, 200, 3), dtype='uint8')
        return self.camera.batch(scene, tick)[0]

    def lock(self):
        samples = [self.sample(i) for i in range(12)]
        self.assertTrue(all(r.get('view_check') for r in samples[:-1]))
        self.assertTrue(samples[-1]['view_stable'])
        self.assertTrue(all(r['alarm'] for r in samples))
        return self.camera.window['history']['backdrop']['locked']

    def test_pan_obstruction_and_recovery_only_on_original_scene(self):
        key = self.lock()
        for begin, scene in ((12, 2), (20, 3), (28, 1)):
            change = [self.sample(i, scene) for i in range(begin, begin+5)]
            self.assertEqual(change[0]['view_check'], 'transition')
            self.assertFalse(any(r.get('view_stable') for r in change))
            self.assertTrue(all(r.get('view_changed') for r in change[2:]))
            back = [self.sample(i) for i in range(begin+5, begin+8)]
            self.assertTrue(all(r.get('view_changed') for r in back[:2]))
            self.assertTrue(back[-1]['view_stable'])
            self.assertEqual(self.camera.window['history']['backdrop']['locked'], key)
            self.assertTrue(all(r['alarm'] for r in change+back))

    def test_no_confirmation_from_frozen_scene_border_clock_or_alternating_views(self):
        for tick in range(32):
            self.assertNotIn('view_stable', self.sample(tick, int(tick > 15 and tick % 2), False))
        for tick in range(32, 48):
            self.assertNotIn('view_stable', self.camera.batch(0, tick, frozen_at=32)[0])

    def test_lost_cannot_clear_through_retransmission_and_new_segment_drops_lock(self):
        self.lock()
        for tick in range(12, 16):
            self.sample(tick, 1)
        for tick in range(16, 22):
            self.assertTrue(self.camera.batch(0, tick, frozen_at=16)[0]['view_changed'])
        saved = json.dumps(self.camera.window)
        self.camera.window['segment'] = 'other'
        self.assertEqual(self.sample(22)['view_check'], 'checking')
        self.camera.window = json.loads(saved)
        self.assertEqual(self.sample(50)['view_check'], 'checking')

    def test_corrupt_template_keeps_primary_alarm_but_cannot_authorize(self):
        self.lock()
        self.camera.window['history']['backdrop']['locked'] = '!'
        row = self.sample(12)
        self.assertTrue(row['alarm'] and row['comparison_failed'])
        self.assertNotIn('view_stable', row)
        self.assertFalse(self.camera.window['history'])

    def test_advancing_corner_clock_alone_cannot_restore_view(self):
        self.lock()
        for tick in range(12, 16):
            self.sample(tick, 1)
        for tick in range(16, 29):
            self.assertTrue(self.sample(tick, moving=False)['view_changed'])
        self.assertTrue([self.sample(i) for i in range(29, 32)][-1]['view_stable'])

    def test_only_the_initial_stable_landmarks_may_count_towards_recovery(self):
        from generic_agents import fire_fixed_edges as grid
        import numpy as np
        from datetime import datetime, timedelta, timezone

        fixed = [0, 2, 5, 8, 20, 22, 45, 48]
        transient = [10, 12, 15, 18, 30, 32, 55, 58]
        base = np.zeros((60, 256, 4), bool)
        base[fixed + transient, :28, ::2] = True
        frames = [base]
        for i in range(3):
            frame = base.copy()
            frame[transient] = False
            frame[59, i, 0] = True
            frames.append(frame)
        obscured = base.copy()
        obscured[fixed] = False
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        with patch.object(grid, '_signature', side_effect=[*frames, obscured]):
            seed = None
            for i in range(4):
                seed = grid.seed(seed, start + timedelta(milliseconds=250*i), b'')
            self.assertFalse(grid.compare(seed, b''))
