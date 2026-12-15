"""Offline smoke detail tests. Use the local OpenCV runtime."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import unittest

try:
    import cv2
    import numpy as np
except ModuleNotFoundError as exc:
    raise unittest.SkipTest('requires the local vision environment') from exc

from generic_agents.smoke_fixed_view import assess_view, camera_view, comparable_views, detail_lead
from generic_agents.smoke_sequence import SmokeFrame
from generic_agents.smoke_triage import triage_smoke


class CameraChecks(unittest.TestCase):
    def setUp(self):
        self.image = np.random.default_rng(535).integers(20, 230, (393, 681, 3), dtype=np.uint8)
        self.o = SmokeFrame('orchard', 'ridge', 'west', sha256(b'frame1').hexdigest(),
                            datetime(2026, 1, 1, tzinfo=timezone.utc), .07)
        self.a = camera_view(self.o, self.image, detector=self.detect)
        self.next = replace(self.o, frame_id=sha256(b'frame2').hexdigest(),
                            captured_at=self.o.captured_at + timedelta(seconds=60))
        self.b = camera_view(self.next, self.image + 1, detector=self.detect)

    @staticmethod
    def detect(_):
        return .56, (.4, .2, .5, .3)

    def test_temporal_detail_cannot_turn_a_weak_signal_into_an_alarm(self):
        lead = detail_lead(self.b, [self.a])
        self.assertEqual(lead.evidence_ids, (self.o.frame_id, self.next.frame_id))
        self.assertFalse(triage_smoke(self.next, [self.o]).alarm)
        self.assertEqual(len(self.a.details), 6)
        self.assertIsNone(detail_lead(self.a, []))
        self.assertTrue(all(0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1
                            for _, (x1, y1, x2, y2) in self.a.details))
        self.assertAlmostEqual(self.a.details[0][1][0], (340 + .4 * 341)/681)

    def test_extent_cannot_override_a_configured_alarm_and_does_not_diagnose_fog(self):
        wide = replace(self.b, observation=replace(self.next, score=.42, box=(0, .2, 1, .65)))
        check = assess_view(wide, [self.a], threshold=.41)
        self.assertTrue(check.check_extent and check.triage.alarm)
        self.assertIn('立即核实', check.instruction)
        self.assertFalse(assess_view(wide).check_extent)
        single = replace(wide, observation=replace(wide.observation, box=None))
        self.assertTrue(assess_view(single, threshold=.35).triage.alarm)

    def test_refinement_is_separate_from_primary_decision(self):
        result = assess_view(self.b, [self.a])
        self.assertIsNotNone(result.detail)
        self.assertIn('放大核查', result.instruction)
        self.assertFalse(result.triage.alarm)
        self.assertFalse(result.check_extent)

    def test_replay_even_with_changed_container_or_duplicate_time_is_not_another_view(self):
        duplicate = camera_view(self.next, self.image, detector=self.detect)
        self.assertIsNone(detail_lead(duplicate, [self.a]))
        self.assertEqual(comparable_views(self.b, [self.a, self.a]), ())
        self.assertEqual(comparable_views(self.b, [self.b, self.a]), ())

    def test_different_angle_blank_scene_and_zoom_are_excluded(self):
        for image in [np.roll(self.image, 36, axis=1), np.zeros_like(self.image),
                      cv2.resize(self.image, (730, 480))]:
            changed = camera_view(self.next, image, detector=self.detect)
            self.assertIsNone(detail_lead(changed, [self.a]))

    def test_attention_requires_same_scope_camera_angle_and_past_time(self):
        for mutation in (dict(scope_id='elsewhere'), dict(source_id='other'), dict(view_id='east'),
                         dict(view_id=''), dict(frame_id=self.next.frame_id),
                         *(dict(captured_at=self.next.captured_at - timedelta(seconds=age))
                           for age in (-1, 0, 1, 181))):
            prior = replace(self.a, observation=replace(self.o, **mutation))
            self.assertIsNone(detail_lead(self.b, [prior]))

    def test_no_candidate_on_large_box_low_score_or_no_match(self):
        for score, box in [(.99, (0, 0, 1, 1)), (.49, (.4, .2, .5, .3)), (.94, (.8, .8, .9, .9))]:
            new = camera_view(self.next, self.image + 1, detector=lambda _: (score, box))
            self.assertIsNone(detail_lead(new, [self.a]))

    def test_invalid_pixels_and_predictions_rejected_without_altering_prior_alert(self):
        strong = replace(self.o, score=.86)
        for image in (self.image[:10], self.image[:, :, 0], self.image.astype(np.float32)):
            with self.assertRaises(ValueError):
                camera_view(strong, image)
        for value in [(float('nan'), None), (.9, (0, 0, 2, 1)), (True, (.4, .2, .5, .3))]:
            with self.assertRaises(ValueError):
                camera_view(strong, self.image, detector=lambda _: value)
        self.assertTrue(triage_smoke(strong).alarm)


if __name__ == '__main__':
    unittest.main()
