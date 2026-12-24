"""A new connection to a displaced camera cannot certify the old location."""
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from unittest import TestCase, skipUnless

from tests import test_fire_backdrop as cameras


@skipUnless(importlib.util.find_spec('cv2'), 'Needs the local vision runtime')
class Reconnect(TestCase):
    def setUp(self):
        self.camera = cameras.Background()
        self.camera.setUp()
        self.camera.window['area'] = {}
        self.assertTrue(self.batch(0,0,1,2)[-1]['view_stable'])

    def batch(self, scene, *ticks):
        rows = self.camera.batch(scene, *ticks, moving=True)
        history = self.camera.window['history']
        if 'area' in history:
            self.camera.window['area'] = history.pop('area')
        self.assertTrue(all(x['alarm'] and not x.get('comparison_failed') for x in rows))
        return rows

    def break_read(self):
        # No timestamps, votes or smoke matches survive. Simulate a fresh
        # process with just the serialized pending-view check for this watch.
        self.camera.window = dict(batch=0, segment='next',
            area=json.loads(json.dumps(self.camera.window['area'])))

    def displace(self):
        rows = self.batch(1,3,4,5)
        self.assertTrue(rows[-1].get('view_changed'))

    def test_cut_on_the_new_scene_requires_return_to_original(self):
        self.displace()
        self.break_read()
        later = self.batch(1,6,7,8,9,10)
        self.assertFalse(any(x.get('view_stable') for x in later))
        self.assertTrue(all(x.get('view_changed') for x in later))
        reference = self.camera.window['area']['origin']
        self.assertEqual(set(reference), {'features','edges','shape','return_origin'})
        self.assertEqual(len(reference['return_origin']['cells']),60)
        self.assertTrue(all(x.get('view_changed') for x in self.batch(0,11,12)))
        self.assertTrue(self.batch(0,13)[0]['view_stable'])
        self.assertEqual(self.camera.window['area'],dict(origin=reference))

    def test_displacement_entirely_between_connections(self):
        self.break_read()
        new = self.batch(1,3,4,5,6,7)
        self.assertTrue(all(x.get('view_changed') or x.get('view_check')=='unconfirmed' for x in new))
        self.assertTrue(new[-1].get('view_changed'))
        self.assertTrue(self.batch(0,8,9,10)[-1]['view_stable'])

    def test_clean_handoff_does_not_report_camera_movement(self):
        self.break_read()
        reconnect = self.batch(0,3,4,5,6,7)
        self.assertFalse(any(x.get('view_changed') for x in reconnect))
        self.assertTrue(all(x.get('view_check')=='unconfirmed' for x in reconnect[:2]))
        self.assertTrue(all(x.get('view_stable') for x in reconnect[2:]))

    def test_only_exact_last_sample_can_anchor_a_successor_review(self):
        import cv2
        import numpy as np
        from generic_agents.fire_inference_worker import _score
        from generic_agents.fire_visibility import breaks_view

        def photo(scene,tick):
            pixels = self.camera.scenes[scene].copy()
            pixels[:12,:18] = round(tick*41)%256
            rng = np.random.default_rng(round(tick*100))
            pixels[108:124,172:188] = rng.integers(0,256,(16,16,3),dtype=np.uint8)
            return cv2.imencode('.jpg',pixels)[1].tobytes()

        stamp = datetime(2024,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=500)
        original = json.dumps(self.camera.window)
        def review(*, tick=2, earlier=0, segment='lease', scene=0, paired=True):
            ctx = dict(self.camera.context,_check_pairs=paired,
                       _segment=dict(self.camera.window,segment=segment,batch=2))
            pair = [(stamp-timedelta(milliseconds=earlier),photo(0,tick)),
                    (stamp+timedelta(milliseconds=100),photo(scene,3))]
            return _score(self.camera.detector,pair,ctx)
        checks = review()
        self.assertTrue(all(r.get('view_check')=='checking' and not r.get('view_stable') for r in checks))
        for args in (dict(tick=4),dict(earlier=1),dict(segment='other'),dict(scene=1),dict(paired=False)):
            with self.subTest(args=args):
                self.assertTrue(any(breaks_view(r) for r in review(**args)))
        self.assertEqual(original,json.dumps(self.camera.window))

    def test_repeated_cut_cannot_add_two_partial_returns(self):
        self.displace()
        self.break_read()
        self.batch(0,6,7)
        self.break_read()
        self.assertTrue(all(x.get('view_changed') for x in self.batch(0,8,9)))
        self.assertTrue(self.batch(0,10)[0]['view_stable'])

    def test_time_gap_and_resolution_change_do_not_reseed(self):
        import cv2
        self.displace()
        self.camera.scenes.append(cv2.resize(self.camera.scenes[0], (480,270)))
        self.assertTrue(all(x.get('view_changed') for x in self.batch(1,17,18,19,20)))
        self.assertTrue(all(x.get('view_changed') for x in self.batch(2,21,22,23,24)))
        self.assertTrue(all(x.get('view_changed') for x in self.batch(1,25,26,27)))
        self.assertTrue(self.batch(0,28,29,30)[-1]['view_stable'])

    def test_cut_between_suspected_and_confirmed_departure(self):
        self.assertEqual(self.batch(1,3)[0]['view_check'],'transition')
        self.break_read()
        self.assertFalse(any(x.get('view_stable') for x in self.batch(1,4,5,6,7,8)))

    def test_gap_inside_one_batch_cannot_turn_new_scene_into_a_location(self):
        rows = self.batch(1,3,4,5,16,17,18,19)
        self.assertFalse(any(x.get('view_stable') for x in rows))

    def test_fixed_edges_have_no_votes_or_images_from_an_old_connection(self):
        from tests.test_fire_fixed_edges import MovingForeground
        edge = MovingForeground()
        edge.setUp()
        self.addCleanup(edge.doCleanups)
        self.camera = edge.camera
        self.camera.window['area'] = {}
        edge.lock()
        self.camera.window['area'] = self.camera.window['history'].pop('area')
        self.assertEqual(set(self.camera.window['area']['origin']),{'locked','common','shape'})
        self.break_read()
        moved = [edge.sample(i,1) for i in range(12,18)]
        self.assertFalse(any(r.get('view_stable') for r in moved))
        self.assertTrue(moved[-1]['view_changed'])
        back = [edge.sample(i,0) for i in range(18,21)]
        self.assertTrue(back[-1]['view_stable'])
