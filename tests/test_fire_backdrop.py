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

    def batch(self, scene, *ticks, frozen_at=None):
        """Each tick represents 250 ms. Only a corner clock changes within a view."""
        import cv2
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        frames = []
        for tick in ticks:
            photo = self.scenes[scene].copy()
            photo[:12, :18] = round((tick if frozen_at is None else frozen_at) * 41) % 256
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

    def test_loss_and_recovery_keep_the_original_landmarks_and_alarm(self):
        from generic_agents.fire_watch_coverage import _state, _UNCERTAIN, _CLEAR
        from generic_agents.fire_visibility import picture_issue
        ref = self.ready()
        rows = self.batch(1, 3, 4) + self.batch(1, 5, 6, 7, 8)
        rows += self.batch(0, 9, 10) + self.batch(0, 11)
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
        restored = self.batch(0, 16, 17, 18)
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
