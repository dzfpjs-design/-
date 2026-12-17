"""Pure decision checks run in the API venv; pixel checks use the vision venv."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from generic_agents.smoke_detector import SmokeDetector, _Detector, _decode, _judge
from generic_agents.smoke_sequence import SmokeFrame


class SmokeDecisions(TestCase):
    def setUp(self):
        self.first = SmokeFrame('one', 'hill', 'west', sha256(b'1').hexdigest(),
                                datetime(2026, 1, 1, tzinfo=timezone.utc), .04, None,
                                .8, (.2, .1, .4, .2))
        self.next = replace(self.first, frame_id=sha256(b'2').hexdigest(),
                            captured_at=self.first.captured_at + timedelta(seconds=15),
                            second_box=(.2, .1, .45, .22))

    def test_auxiliary_requires_motion_and_same_location(self):
        for prior in ((), (replace(self.first, second_box=self.next.second_box),),
                      (replace(self.first, second_box=(.6, .6, .7, .7)),),
                      (replace(self.first, second_score=.49),)):
            self.assertEqual(_judge(self.next, prior, .5)['support_count'], 0)
        result = _judge(self.next, (self.first,), .5)
        self.assertEqual(result['category'], 'weak')
        self.assertFalse(result['alarm'])
        self.assertFalse(result['follow_up'])
        self.assertEqual(result['support_count'], 2)
        self.assertIsNone(result['box'])
        self.assertIsNone(result['follow_up_box'])
        self.assertEqual(result['smoke_probability'], .04)
        self.assertEqual(result['secondary_score'], .8)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))

    def test_broad_high_score_requires_review_never_vetoes_alarm(self):
        result = _judge(replace(self.next, score=.5, box=(.1, .1, .9, .8)), (), .5)
        self.assertEqual(result['category'], 'broad')
        self.assertTrue(result['alarm'])
        self.assertTrue(result['follow_up'])
        self.assertIn('云雾', result['reason'])
        self.assertEqual(result['smoke_probability'], .5)

    def test_persistent_primary_reviews_keep_their_location_and_original_score(self):
        for box, previous, category in (
                ((.15, .1, .31, .28), (.1, .1, .26, .28), 'persistent'),
                ((.1, .1, .9, .8), (.05, .1, .78, .8), 'broad')):
            current = replace(self.next, score=.4, box=box)
            result = _judge(current, (replace(self.first, score=.7, box=previous),), .5)
            self.assertEqual(result['category'], category)
            self.assertTrue(result['follow_up'])
            self.assertFalse(result['alarm'])
            self.assertEqual(result['follow_up_box'], list(box))
            self.assertEqual(result['smoke_probability'], .4)
            self.assertEqual(result['support_count'], 2)

    def test_broad_auxiliary_alone_does_not_escalate(self):
        frame = replace(self.next, second_box=(.1, .1, .9, .8))
        prior = replace(self.first, second_box=(.15, .05, .85, .8))
        self.assertFalse(_judge(frame, (prior,), .5)['follow_up'])

    def test_missing_localization_never_hides_primary_alarm(self):
        result = _judge(replace(self.next, score=.71, second_score=None), (), .7)
        self.assertTrue(result['alarm'])
        self.assertEqual(result['category'], 'alert')
        self.assertIsNone(result['follow_up_box'])
        self.assertIsNone(result['secondary_score'])

    def test_identical_weights_rejected(self):
        with patch('generic_agents.smoke_detector._Detector', return_value=Mock(digest='same')):
            with self.assertRaisesRegex(ValueError, 'distinct'):
                SmokeDetector('a', 'b')


@skipUnless(find_spec('cv2') and find_spec('numpy'), 'requires local vision environment')
class SmokePixels(TestCase):
    def setUp(self):
        import numpy as np
        from PIL import Image

        image = np.random.default_rng(12).integers(10, 230, (360, 640, 3), dtype=np.uint8)
        self.images = []
        for pixels in (image, image + 1, image + 2, np.full_like(image, 80)):
            stream = BytesIO()
            Image.fromarray(pixels).save(stream, format='PNG')
            self.images.append(stream.getvalue())
        self.fields = dict(scope_id='a', source_id='camera', view_id='fixed')
        with patch('generic_agents.smoke_detector._Detector',
                   side_effect=(Mock(digest='one', return_value=(.1, None)),
                                Mock(digest='two', return_value=(.8, (.1, .1, .25, .25))))):
            self.detector = SmokeDetector('a', 'b')

    def analyze(self, number, seconds, **overrides):
        return self.detector.analyze(self.images[number],
                                     captured_at=datetime.fromtimestamp(seconds, tz=timezone.utc),
                                     **{**self.fields, **overrides})

    def test_real_registration_rejects_replay_and_changed_view(self):
        self.assertNotEqual(self.analyze(0, 0)['observation_issue'], 'secondary_repeat')
        self.detector.secondary.return_value = (.84, (.1, .1, .29, .28))
        self.assertNotEqual(self.analyze(1, 6, scope_id='b')['observation_issue'], 'secondary_repeat')
        self.assertNotEqual(self.analyze(1, 7, source_id='other')['observation_issue'], 'secondary_repeat')
        self.assertNotEqual(self.analyze(1, 8, view_id='moving')['observation_issue'], 'secondary_repeat')
        self.assertNotEqual(self.analyze(3, 9)['observation_issue'], 'secondary_repeat')
        self.assertEqual(self.analyze(1, 10)['observation_issue'], 'secondary_repeat')
        self.assertNotEqual(self.analyze(1, 14)['observation_issue'], 'secondary_repeat')
        self.assertNotEqual(self.analyze(2, 12)['observation_issue'], 'secondary_repeat')
        self.assertNotEqual(self.analyze(2, 195)['observation_issue'], 'secondary_repeat')

    def test_bad_input_and_auxiliary_failure(self):
        for bad in [b'', b'not an image', self.images[0][:32]]:
            with self.assertRaises((ValueError, OSError)):
                _decode(bad)
        self.detector.primary.return_value = (.65, None)
        self.detector.secondary.side_effect = RuntimeError('unavailable')
        result = self.analyze(1, 2)
        self.assertTrue(result['alarm'])
        self.assertIsNone(result['secondary_score'])
        self.detector.primary.side_effect = RuntimeError('primary')
        with self.assertRaisesRegex(RuntimeError, 'primary'):
            self.analyze(1, 3)

    def test_letterbox_mapping_and_invalid_scores(self):
        import numpy as np
        test = _Detector.__new__(_Detector)
        test.size, test.name, test.model = 640, 'images', Mock()
        values = np.array([[[320], [320], [320], [180], [.75]]], np.float32)
        test.model.run.return_value = [values]
        self.assertEqual(test(_decode(self.images[0])), (.75, (.25, .25, .75, .75)))
        values[0, 4] = np.nan
        with self.assertRaises(ValueError):
            test(_decode(self.images[0]))

    def test_capture_quality_requests_are_separate_from_smoke_events(self):
        first = self.analyze(0, 0)
        self.assertFalse(first['follow_up'])
        self.assertEqual(first['observation_issue'], 'single_frame')
        self.detector.secondary.return_value = (.12, None)
        self.assertFalse(self.analyze(0, 1)['needs_observation'])
        frozen = self.analyze(0, 2)
        self.assertEqual(frozen['observation_issue'], 'frozen')
        self.assertFalse(frozen['follow_up'])
        self.assertEqual(self.analyze(1, 0)['observation_issue'], 'stale')
        blank = self.analyze(3, 10)
        self.assertEqual(blank['observation_issue'], 'low_detail')
        self.assertFalse(blank['alarm'])
        self.detector.primary.return_value = (.67, None)
        self.assertTrue(self.analyze(3, 11)['alarm'])

    def test_bad_pin_rejected_before_inference(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        if not find_spec('onnxruntime'):
            self.skipTest('requires local inference environment')
        with TemporaryDirectory() as root:
            model = Path(root) / 'input.onnx'
            model.write_bytes(b'unverified')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                _Detector(model, 1280, '0' * 64)
