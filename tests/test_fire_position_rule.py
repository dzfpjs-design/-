"""Location voting and clock checks. Originals stay in the offline research folder."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

READY = find_spec('numpy') is not None
if READY:
    from scripts import fire_cross_clock as clock, fire_position_rule as rule

NONE = (0, None)
TINY = [.10, .10, .12, .12]
LARGE = [.64, .12, .80, .28]
PIN = '92e1e6e9e2b0c9b9d7755a046b96907a01aac9a4e607bd4b5c4db3a6cc242d5d'
CLOCK = '3bd76e0bbc0371b133c0cd0e004b5d0d72cc6a33805e2f0a30eb9cce3b5db1e9'


def views():
    return [[NONE for _ in range(3)] for _ in range(4)]


@unittest.skipUnless(READY, 'Requires the offline image evaluation environment')
class TestPositions(unittest.TestCase):
    def test_no_wide_override_and_no_mandatory_prior(self):
        crops = views()
        crops[0] = [(.23, TINY), (.05, TINY), NONE]
        crops[1] = [(.92, LARGE), (.90, LARGE), (.81, LARGE)]
        _, result = rule.choices(crops)
        self.assertTrue(all(b == TINY for b in result.values()))
        crops[0] = [NONE]*3
        _, result = rule.choices(crops)
        self.assertIsNone(result['small'])
        self.assertEqual(result['spatial'], LARGE)
        self.assertEqual(result['temporal'], LARGE)

    def test_agreement_requires_distinct_models_and_either_repeat_or_support(self):
        crops = views()
        crops[1] = [(.92, LARGE), (.9, LARGE), NONE]
        previous, first = rule.choices(crops)
        self.assertEqual(first['unrestricted'], LARGE)
        self.assertIsNone(first['temporal'])
        self.assertEqual(rule.choices(crops, prior=previous)[1]['temporal'], LARGE)
        self.assertIsNone(rule.choices(crops, prior={'large': [TINY]})[1]['temporal'])
        overlap = [.42, .18, .55, .35]
        crops[0] = [(.82, overlap), NONE, NONE]
        crops[1] = [(.85, overlap), NONE, NONE]
        self.assertIsNone(rule.choices(crops)[1]['spatial'])
        crops[0][2] = crops[1][2] = (.2, overlap)
        self.assertEqual(rule.choices(crops)[1]['spatial'], overlap)

    def test_malformed_view_fails_closed(self):
        for pair in [(float('nan'), TINY), (.31, [0, 0, 2, 1]), (True, TINY)]:
            crops = views()
            crops[1][2] = pair
            with self.assertRaises(ValueError):
                rule.choices(crops)

    @unittest.skipUnless(find_spec('cv2') and find_spec('numpy'), 'Vision runtime required')
    def test_cut_on_camera_change_duplicate_clock_jump_or_window(self):
        from generic_agents import smoke_fixed_view as fixed
        old = dict(id='a', group='g1', camera='c1', window=1, frame=13)
        new = dict(old, id='b', frame=14)
        with patch('generic_agents.smoke_detector._decode', side_effect=lambda x: x), patch.object(
                fixed, 'landmarks', side_effect=lambda x: dict(pixels_sha256=x)), patch.object(
                fixed, 'same_background', return_value=True) as background:
            self.assertTrue(rule.stable(old, new, b'a', b'b'))
            for changes in [dict(group='g2'), dict(camera='c2'), dict(window=2), dict(id='a'),
                            dict(frame=13), dict(frame=15), dict(stamp=95)]:
                self.assertFalse(rule.stable(old, {**new, **changes}, b'a', b'b'))
            self.assertFalse(rule.stable(old, new, b'a', b'a'))
            for age in (-1, 0, 1, 181):
                self.assertFalse(rule.stable(dict(old, stamp=100), dict(new, stamp=100+age), b'a', b'b'))
            self.assertTrue(rule.stable(dict(old, stamp=100), dict(new, stamp=160), b'a', b'b'))
            background.return_value = False
            self.assertFalse(rule.stable(old, new, b'a', b'b'))

    @unittest.skipUnless(os.getenv('GA_FIRE_POS') and find_spec('cv2'), 'Private cohorts required')
    def test_replay_proposals_and_official_recordings(self):
        from scripts import fire_position_audit as audit
        root = Path(os.environ['GA_FIRE_POS'])
        expected = json.loads(clock.checked(root/audit.p.batch.HOME/'position-report.json', PIN))
        self.assertEqual(audit.evaluate(root), expected)
        results = expected['results']
        self.assertEqual(results['main']['temporal']['hit'], 25)
        self.assertEqual(results['vn']['temporal']['hit'], 28)
        self.assertEqual(results['vn']['temporal']['off'], 26)
        self.assertEqual(results['stress']['temporal']['proposed'], 4)
        self.assertEqual(results['archive']['temporal']['hit'], 130)


@unittest.skipUnless(READY, 'Requires the offline image evaluation environment')
class TestClocks(unittest.TestCase):
    def test_readability_timezone_boundaries_and_separate_exif(self):
        def scan(text):
            return [dict(text=text, confidence=1.)]

        for text in ('20260308.023010', '20261101.013000', '20250230.130000',
                     '20250908.145822 PST', '20250820.128533 PDT'):
            self.assertIsNone(clock.displayed(scan(text)))
        ok = scan('20250908.145822 PDT')
        self.assertEqual(clock.displayed(ok), 1757368702)
        self.assertIsNone(clock.displayed(ok+ok))
        self.assertIsNone(clock.displayed([dict(ok[0], confidence=.6)]))
        f = dict(sha256='sha', stamp=1757368762, t=60)
        r = clock.inspect(dict(zero=1757368702), f, scan('2025-09-08 14:59:22.100'), f['stamp'])
        self.assertTrue(r['check_window'])
        self.assertEqual(r['state'], 'review')
        self.assertIsNone(clock.inspect(dict(zero=1757368702), f, [], f['stamp'])['display'])

    @unittest.skipUnless(os.getenv('GA_FIRE_POS'), 'Local original headers required')
    def test_local_clock_headers_remain_bound_to_each_original(self):
        root = Path(os.environ['GA_FIRE_POS'])
        target = root/clock.registry.OUT/'clocks'/'report.json'
        report = json.loads(clock.checked(target, CLOCK))
        self.assertEqual(clock.evaluate(root), report)
        self.assertEqual(report['counts']['manual_conflicts'], 5)
        self.assertEqual(report['counts']['clock_triplets'], 32)
