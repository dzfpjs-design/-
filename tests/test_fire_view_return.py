"""Reacquiring a displaced camera must not promote a partial or replayed scene."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from generic_agents import fire_backdrop, fire_fixed_edges
from generic_agents.fire_inference_worker import _score
from tests import test_fire_backdrop as cameras


@skipUnless(importlib.util.find_spec('cv2'), 'Requires the local vision processor')
class Reentry(TestCase):
    def setUp(self):
        self.camera = cameras.Background()
        self.camera.setUp()

    def leave(self):
        self.camera.ready()
        self.assertTrue(self.camera.batch(1, 3, 4, 5)[-1]['view_changed'])

    def reject(self, frames):
        for row in frames:
            self.assertTrue(row.get('view_changed') and row['alarm'])
            self.assertFalse(row.get('view_stable') or row.get('comparison_failed'))

    def test_one_uncovered_side_cannot_restore_a_location(self):
        self.leave()
        cropped = self.camera.scenes[0].copy()
        cropped[:,120:] = self.camera.scenes[1][:,120:]
        self.camera.scenes.append(cropped)
        self.reject(self.camera.batch(2, 6, 7, 8, 9, 10, moving=True))

    def test_center_is_covered_while_peripheral_landmarks_are_intact(self):
        self.leave()
        blocked = self.camera.scenes[0].copy()
        blocked[40:200,60:260] = self.camera.scenes[1][40:200,60:260]
        self.camera.scenes.append(blocked)
        self.reject(self.camera.batch(2, 6, 7, 8, 9, moving=True))

    def test_small_zoom_with_many_nearby_keypoints(self):
        import cv2
        scene = cv2.resize(self.camera.scenes[0][:120,:160],(320,240))
        self.camera.scenes[0] = cv2.cvtColor(cv2.cvtColor(scene,cv2.COLOR_BGR2GRAY),cv2.COLOR_GRAY2BGR)
        self.leave()
        transform = cv2.getRotationMatrix2D((160,120),0,1.02)
        self.camera.scenes.append(cv2.warpAffine(self.camera.scenes[0],transform,(320,240)))
        self.reject(self.camera.batch(2, 6, 7, 8, 9, moving=True))

    def test_clock_alone_and_repeated_pictures_do_not_restore_a_location(self):
        self.leave()
        self.reject(self.camera.batch(0, 6, 7, 8, 9))
        for tick in range(10,18):
            self.reject(self.camera.batch(0, tick, frozen_at=tick%2, moving=True))
        self.assertTrue(self.camera.batch(0, 18, 19, 20, moving=True)[-1]['view_stable'])

    def test_fast_four_frame_loop_cannot_confirm_return(self):
        import numpy as np
        from types import SimpleNamespace

        base = np.zeros((60,256,4),bool)
        base[:,:28,::2] = True
        mask = fire_fixed_edges._matching(base,base).tolist()
        state = dict(locked=fire_fixed_edges._pack(base),common=mask,recent=[],ready=True,
                     shape=[240,320],last='',lost=True)
        now = datetime(2026,1,1,tzinfo=timezone.utc)
        for i in range(12):
            frame = base.copy()
            frame[59,40+i%4,0] = True
            view = SimpleNamespace(shape=(240,320),pixels_sha256=bytes([i]))
            with patch.object(fire_fixed_edges,'_signature',return_value=frame):
                state = fire_backdrop._step(state,view,dict(visibility='detail'),
                                            now+timedelta(milliseconds=i*125),b'',False)
            self.assertTrue(state['lost'])

    def test_three_matching_frames_must_share_the_same_edge_cells(self):
        import numpy as np
        first = [0, 2, 5, 8, 20, 22, 45, 48]
        other = [10, 12, 15, 18, 30, 32, 55, 58]
        base = np.zeros((60,256,4),bool)
        base[first+other,:28,::2] = True
        mask = fire_fixed_edges._matching(base,base).tolist()
        state = dict(locked=fire_fixed_edges._pack(base),common=mask,recent=[],ready=True,
                     shape=[240,320],last='',lost=True)
        from types import SimpleNamespace
        now = datetime(2026,1,1,tzinfo=timezone.utc)
        for i,cells in enumerate((first,other,first,other,other,other)):
            frame = np.zeros_like(base)
            frame[cells] = base[cells]
            frame[59,i,0] = True
            view = SimpleNamespace(shape=(240,320),pixels_sha256=bytes([i]))
            with patch.object(fire_fixed_edges,'_signature',return_value=frame):
                state = fire_backdrop._step(state,view,dict(visibility='detail'),
                                            now+timedelta(milliseconds=i*250),b'',False)
            self.assertEqual(state['lost'], i < 5)
            self.assertEqual(state['common'], mask)


@skipUnless(os.getenv('GA_FIRE_WIRE_ARCHIVE') and importlib.util.find_spec('cv2'),
            'Requires the open development archive in the vision environment')
class OriginalSequence(TestCase):
    def test_two_passes_against_original_relay_bytes(self):
        from generic_agents.fire_compute import load_detector
        from scripts.fire_alert_video import checked
        from fractions import Fraction
        root = Path(os.environ['GA_FIRE_WIRE_ARCHIVE'])/'pos02/relay'
        rows = json.loads(checked(root/'result.json',
            '3bd8623c65a7853ab09808d5470b0130b1278bee8d9eeac7cd0a1f8428f2f71d'))['rows']
        self.assertEqual(len(rows),1728)
        detector = load_detector(os.environ.get('GA_SMOKE_PROVIDER','cpu'))
        stamp = datetime(2026,1,1,tzinfo=timezone.utc)
        window = dict(segment='one',batch=0)
        ctx = dict(scope_id='local',source_id='development',view_id='fixed',threshold=.5,_segment=window)
        # The gateway starts with one untimed exposure. Only the next one
        # can seed the first continuous reference. Keep the real loop cadence.
        samples = [(483+n*8)%len(rows) for n in range(344)]
        states = []
        seed = None
        for start in range(0,len(samples),5):
            frames = []
            for n in range(start,min(start+5,len(samples))):
                j = samples[n]
                jpeg = checked(root/f'{j:06d}.jpg',rows[j]['jpeg'])
                frames.append((stamp+timedelta(microseconds=round(Fraction(n*8*100100,3))),jpeg))
            window['batch'] += 1
            scores = _score(detector,frames,ctx)
            window['history'] = json.loads(json.dumps(scores[-1].pop('_next_window')))
            state = window['history']['backdrop']
            if seed is None:
                seed = state['features'],state['return_origin']
            self.assertEqual(seed,(state['features'],state['return_origin']))
            for j,result in zip(samples[start:start+len(scores)],scores,strict=True):
                self.assertFalse(result.get('comparison_failed'))
                self.assertEqual(rows[j]['primary']>=.5,result['alarm'])
                self.assertAlmostEqual(rows[j]['primary'],result['smoke_probability'],delta=.0001)
                self.assertAlmostEqual(rows[j]['secondary'],result['secondary_score'],delta=.0001)
                states.append((j,result.get('view_changed',False),result.get('view_stable',False)))
        self.assertTrue(all(changed and not stable for j,changed,stable in states if j>=750))
        # Demand an actual absence followed by several distinct returning
        # exposures, then a useful recovery before the earlier frame 467.
        after = states[samples.index(3):]
        self.assertTrue(all(changed for j,changed,_ in after[:3]))
        recovered = next(j for j,_,stable in after if stable)
        self.assertLess(recovered,250)
        self.assertTrue(all(stable for j,_,stable in after if recovered<=j<=707))
