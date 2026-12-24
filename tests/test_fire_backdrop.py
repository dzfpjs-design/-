"""Fixed-view continuity through the actual JPEG, feature and handoff path."""
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from threading import Lock
from unittest import TestCase, skipUnless

from generic_agents.fire_inference_worker import _score


@skipUnless(importlib.util.find_spec('cv2'), 'Requires the smoke processor runtime')
class Background(TestCase):
    def setUp(self):
        import numpy as np
        from generic_agents.smoke_detector import SmokeDetector
        self.detector = SmokeDetector.__new__(SmokeDetector)
        self.detector._lock = Lock()
        self.detector._history = OrderedDict()
        self.detector.primary = lambda _: (.91, (.1, .1, .2, .2))
        self.detector.secondary = lambda _: (.72, (.2, .1, .3, .2))
        self.context = dict(scope_id='forest', source_id='one', view_id='fixed', threshold=.5)
        self.window = dict(segment='lease', batch=0)
        rng = np.random.default_rng(381)
        self.scenes = [rng.integers(0, 256, (240, 320, 3), dtype=np.uint8) for _ in range(2)]

    def batch(self, scene, *ticks, frozen_at=None, moving=False):
        """250 ms ticks. Positive returns include motion away from the corner clock."""
        import cv2
        import numpy as np
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        frames = []
        for tick in ticks:
            photo = self.scenes[scene].copy()
            instant = tick if frozen_at is None else frozen_at
            photo[:12, :18] = round(instant * 41) % 256
            if moving:
                rng = np.random.default_rng(round(instant*100))
                photo[108:124,172:188] = rng.integers(0,256,(16,16,3),dtype=np.uint8)
            frames.append((start + timedelta(seconds=tick/4), cv2.imencode('.jpg', photo)[1].tobytes()))
        self.window['batch'] += 1
        rows = _score(self.detector, frames, dict(self.context, _segment=self.window))
        self.assertFalse(self.detector._history)
        packet = rows[-1].pop('_next_window', {})
        self.window['history'] = json.loads(json.dumps(packet))
        return rows

    def ready(self):
        self.batch(0, 0, 1, 2)
        ref = self.window['history']['backdrop']
        self.assertTrue(ref['ready'])
        return ref['features']

    def translate(self, pixels):
        import numpy as np
        self.scenes.append(np.roll(self.scenes[0], pixels, axis=1))
        return len(self.scenes)-1

    def test_motion_during_first_lock_preserves_alarm_and_requires_original_return(self):
        from generic_agents.fire_visibility import breaks_view
        self.batch(0, 0, 1)
        start = self.window['history']['backdrop']['origin']['features']
        departing = self.batch(self.translate(8), 2) + self.batch(self.translate(12), 3)
        self.assertEqual([r.get('view_check') for r in departing], ['transition']*2)
        self.assertFalse(self.window['history']['views'])
        changed = self.batch(self.translate(16), 4, 5, 6, 7, 8)
        self.assertEqual(self.window['history']['backdrop']['features'], start)
        # A, B, A is a repeated image, not three independent returns.
        returning = self.batch(0, 9, 10, moving=True) + self.batch(0, 11, frozen_at=9, moving=True)
        returning += self.batch(0, 12, 13, moving=True)
        for row in departing + changed + returning:
            self.assertTrue(row['alarm'] and breaks_view(row))
            self.assertFalse(row.get('view_stable') or row.get('comparison_failed'))
        self.assertTrue(all(r.get('view_changed') for r in changed + returning))
        self.assertTrue(self.batch(0, 14, moving=True)[0]['view_stable'])
        self.assertNotIn('guarded', self.window['history']['backdrop'])

    def test_replayed_or_reversing_pan_cannot_confirm_or_seed_fallback(self):
        self.batch(0, 0)
        east, west = self.translate(12), self.translate(-12)
        rows = self.batch(east, 1, 2) + self.batch(east, 3, frozen_at=1)
        rows += self.batch(east, 4, 5, 6, 7, 8, frozen_at=1)
        rows += self.batch(east, 9) + self.batch(west, 10) + self.batch(east, 11, 12)
        self.assertTrue(all(r.get('view_check') == 'transition' and not r.get('view_changed')
                            and not r.get('view_stable') and r['alarm'] for r in rows))
        self.assertNotIn('candidate', self.window['history']['backdrop'])
        self.assertTrue(self.batch(east, 13)[0]['view_changed'])

    def test_transient_shift_and_clock_or_lease_boundary(self):
        other = self.translate(12)
        for reset in ('return', 'segment', 'gap', 'view', 'shape'):
            with self.subTest(reset):
                self.window = dict(segment='first', batch=0)
                self.batch(0, 0)
                self.assertEqual(self.batch(other, 1)[0].get('view_check'), 'transition')
                if reset == 'segment':
                    self.window['segment'] = 'second'
                if reset == 'view':
                    self.context['view_id'] = 'second'
                if reset == 'shape':
                    self.scenes[other] = self.scenes[other][:200]
                tick = 12 if reset == 'gap' else 2
                rows = self.batch(0 if reset == 'return' else other, tick, tick+1, tick+2, moving=reset=='return')
                self.assertFalse(any(r.get('view_changed') for r in rows))
                self.assertTrue(rows[-1]['view_stable'])
                self.assertNotIn('guarded', self.window['history']['backdrop'])

    def test_local_motion_keeps_stable_background(self):
        import numpy as np
        self.batch(0, 0)
        moving = self.scenes[0].copy()
        moving[65:167, 100:202] = np.roll(moving[65:167,100:202], 12, axis=1)
        self.scenes.append(moving)
        rows = self.batch(2, 1, 2, 3)
        self.assertTrue(rows[-1]['view_stable'])
        self.assertFalse(any(r.get('view_changed') or r.get('view_check') == 'transition' for r in rows))

    def test_corrupt_origin_fails_closed_and_new_frames_can_restart(self):
        from generic_agents.fire_visibility import breaks_view
        self.batch(0, 0, 1)
        self.window['history']['backdrop']['origin']['features'] = '!'
        rows = self.batch(self.translate(12), 2, 3)
        self.assertTrue(all(r['alarm'] and r.get('comparison_failed') and breaks_view(r) for r in rows))
        self.assertFalse(self.window['history'])
        self.assertTrue(self.batch(0, 4, 5, 6)[-1]['view_stable'])

    def test_common_landmarks_required_over_full_recovery(self):
        from unittest.mock import patch
        from generic_agents.fire_backdrop import _unpack
        self.batch(0, 0)
        shifted = self.batch(self.translate(12), 1, 2, 3)
        self.assertTrue(shifted[-1]['view_changed'])
        points, _ = _unpack(self.window['history']['backdrop']['features'])
        half = len(points)//2
        first, second = list(range(half)), list(range(half,len(points)))
        with patch('generic_agents.fire_backdrop._matches', side_effect=[first,second,first]):
            rows = self.batch(0, 4, 5, 6, moving=True)
        self.assertTrue(all(r.get('view_changed') and not r.get('view_stable') for r in rows))
        self.assertTrue(self.batch(0, 7, 8, 9, moving=True)[-1]['view_stable'])

    def test_loss_and_recovery_keep_the_original_landmarks_and_alarm(self):
        from generic_agents.fire_watch_coverage import _state, _UNCERTAIN, _CLEAR
        from generic_agents.fire_visibility import picture_issue
        ref = self.ready()
        rows = self.batch(1, 3, 4) + self.batch(1, 5, 6, 7, 8)
        rows += self.batch(0, 9, 10, moving=True) + self.batch(0, 11, moving=True)
        self.assertEqual([bool(row.get('view_changed')) for row in rows],
                         [False]*2 + [True]*6 + [False])
        self.assertEqual([bool(row.get('view_stable')) for row in rows], [False]*8+[True])
        self.assertEqual([row.get('view_check') for row in rows], ['transition']*2+[None]*7)
        self.assertEqual([picture_issue(r) for r in rows[:2]], ['unconfirmed']*2)
        self.assertEqual([_state(r) for r in rows], [_UNCERTAIN]*8+[_CLEAR])
        for row in rows:
            self.assertEqual(row['visibility'], 'detail')
            self.assertTrue(row['alarm'])
            self.assertEqual(row['smoke_probability'], .91)
            self.assertNotIn('comparison_failed', row)
        self.assertEqual(self.window['history']['backdrop']['features'], ref)

    def test_fast_burst_and_repeated_pixels_cannot_confirm_a_change(self):
        self.ready()
        rows = self.batch(1, 3, 3.5, 4)
        # Re-send the last image with a new acquisition time.
        rows += self.batch(1, 5, frozen_at=4)
        rows += self.batch(1, 6, 7)
        self.assertFalse(any(row.get('view_changed') for row in rows))
        self.assertTrue(all(r.get('view_check')=='transition' and not r.get('view_stable') for r in rows))
        self.assertTrue(self.batch(1, 8)[0]['view_changed'])

    def test_repeat_after_departure_cannot_restore_the_original_view(self):
        self.ready()
        self.batch(1, 3, 4)
        repeat, = self.batch(1, 5, frozen_at=4)
        self.assertEqual(repeat['view_check'], 'transition')
        self.assertNotIn('view_stable',repeat)
        self.assertTrue(repeat['alarm'])
        back, = self.batch(0, 6)
        self.assertTrue(back['view_stable'])
        self.assertNotIn('view_check',back)

    def test_new_texture_with_stationary_broad_contours_is_not_a_lost_view(self):
        import numpy as np
        # Independent noise replaces the fine details, but the trunks remain.
        bands = (np.arange(320)//35 % 2 * 155).astype(np.uint8)[None, :, None]
        for photo in self.scenes:
            photo[:] = bands + (photo * (100/255)).astype(np.uint8)
        ref = self.ready()
        rows = self.batch(1, 3, 4, 5, 6)
        self.assertFalse(any(row.get('view_changed') for row in rows))
        self.assertEqual(self.window['history']['backdrop']['features'], ref)
        # Move the broad contours as well, with the same fine texture.
        self.scenes[1] = np.roll(self.scenes[1], 17, axis=1)
        self.assertTrue(self.batch(1, 7, 8, 9)[-1]['view_changed'])

    def test_consistent_secondary_predictions_in_a_different_view_cannot_confirm_a_track(self):
        self.ready()
        self.detector.primary = lambda _: (.08, None)
        saved = json.dumps(self.window)
        for tick in (3, 7):
            self.batch(1, tick)
            self.assertEqual(self.window['history']['views'], [])
        self.batch(1, 11)
        self.detector.secondary = lambda _: (.61, (.22, .1, .32, .2))
        row, = self.batch(1, 15)
        self.assertTrue(row['view_changed'])
        self.assertNotIn('temporal_review', row)
        self.assertEqual(self.window['history']['views'], [])
        restored = self.batch(0, 16, 17, 18, moving=True)
        self.assertNotIn('view_changed', restored[-1])
        self.assertFalse(any(r.get('temporal_review') for r in restored))
        self.assertEqual(len(self.window['history']['views']), 1)
        # The exact same series would be eligible without the view-change warning.
        self.window = json.loads(saved)
        del self.window['history']['backdrop']
        self.detector.secondary = lambda _: (.72, (.2, .1, .3, .2))
        for tick in (3, 7, 11):
            self.batch(1, tick)
        self.detector.secondary = lambda _: (.61, (.22, .1, .32, .2))
        control, = self.batch(1, 15)
        self.assertEqual(control['temporal_review']['kind'], 'secondary')

    def test_discontinuities_must_build_a_new_reference(self):
        first = self.ready()
        saved = json.dumps(self.window)
        for key in ('scope_id', 'source_id', 'view_id', 'threshold', 'segment',
                    'batch', 'gap', 'reversed', 'size'):
            with self.subTest(key=key):
                self.window = json.loads(saved)
                context = self.context.copy()
                if key in context:
                    self.context[key] = .55 if key == 'threshold' else 'new'
                if key in ('segment', 'batch'):
                    self.window[key] = 'next' if key == 'segment' else 9
                if key == 'size':
                    self.scenes[1] = self.scenes[1][:200]
                at = {'gap': 11, 'reversed': 1}.get(key, 3)
                rows = self.batch(1, at, at+1, at+2)
                self.assertFalse(any(row.get('view_changed') for row in rows))
                ref = self.window['history']['backdrop']
                self.assertTrue(ref['ready'])
                self.assertNotEqual(ref['features'], first)
                self.context = context

    def test_loss_of_signal_forgets_the_reference_without_dropping_an_alarm(self):
        import cv2
        from tests.test_fire_signal_loss import notice
        self.ready()
        self.assertTrue(self.batch(1, 3, 4, 5)[-1]['view_changed'])
        self.scenes.append(cv2.cvtColor(notice(250, 10, '18:32:00'), cv2.COLOR_GRAY2BGR))
        row, = self.batch(2, 6)
        self.assertTrue(row['signal_missing'] and row['alarm'])
        self.assertNotIn('backdrop', self.window['history'])
        self.assertFalse(any(row.get('view_changed') for row in self.batch(1, 7, 8, 9)))

    def test_check_survives_unusable_landmarks_but_not_fresh_lease_or_clock_break(self):
        from unittest.mock import patch
        from generic_agents.fire_watch_coverage import _state, _UNCERTAIN
        with patch('generic_agents.fire_backdrop._distributed', return_value=False):
            first = self.batch(0, 0, 4)
            later = self.batch(0, 8, 9)
            self.assertEqual([r['view_check'] for r in first+later], ['checking']*2+['unconfirmed']*2)
            from generic_agents.fire_visibility import breaks_view, picture_issue
            self.assertFalse(any(breaks_view(r) for r in first))
            self.assertTrue(all(breaks_view(r) and picture_issue(r)=='unconfirmed' for r in later))
            self.assertTrue(all(_state(r)==_UNCERTAIN and r['alarm'] for r in first+later))
            self.assertEqual(self.batch(0, 18)[0]['view_check'], 'checking')
            self.window['segment'] = 'new'
            self.assertEqual(self.batch(0, 26)[0]['view_check'], 'checking')
        self.assertTrue(self.batch(0, 27, 28, 29)[-1]['view_stable'])
        self.assertNotIn('checking_since', self.window['history'])

    def test_invalid_reference_does_not_drop_the_alarm(self):
        self.ready()
        self.window['history']['backdrop']['features'] = '!'
        rows = self.batch(1, 3, 4, 5)
        self.assertTrue(all(r['alarm'] and r['comparison_failed'] and not r.get('view_stable') for r in rows))
        self.assertFalse(self.window['history'])
