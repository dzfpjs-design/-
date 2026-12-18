"""Offline proposal diagnostics cannot change the sealed per-image decisions."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.fire_sai_review import card, review, RED_OVERLAY
from scripts.fire_sai_results import breakdown
from scripts.fire_sai_source import encode, sha
from tests.test_fire_sai_score import A, B, FULL, LEFT, RIGHT, row


def prediction(key=A, **fields):
    defaults = dict(primary=.12, primary_box=LEFT, secondary=.49, secondary_box=RIGHT,
                    candidate=.08, candidate_box=None, alarm=False, base=None,
                    pixels=key, us=[1000, 1000])
    return row(key, **{**defaults, **fields})


class Review(unittest.TestCase):
    def test_inactive_rule_uses_primary_top_box_only_as_a_clue(self):
        file = card(prediction(RED_OVERLAY), [LEFT])
        self.assertTrue(file['overlay'])
        self.assertEqual(file['alarm'], dict(group='miss', box=None,
            proposal=dict(box=LEFT, score=.12, aligned=True, iou=1.)))
        self.assertEqual(file['primary'], file['alarm'])
        self.assertEqual(file['secondary']['proposal'], dict(
            box=RIGHT, score=.49, iou=0., aligned=False))
        self.assertEqual(file['candidate']['proposal'], dict(
            box=None, score=.08, iou=None, aligned=False))

    def test_boundary_match_any_annotation_and_empty_label(self):
        top = [0., 0., .1, 1.]
        sample = prediction(candidate_box=top, secondary=.5)
        positive = card(sample, [RIGHT, FULL])
        self.assertEqual(positive['candidate']['proposal']['iou'], .1)
        self.assertTrue(positive['candidate']['proposal']['aligned'])
        self.assertEqual(positive['secondary'], dict(group='hit', box=RIGHT))
        empty = card(sample, [])
        self.assertEqual(empty['alarm']['group'], 'quiet')
        self.assertFalse(empty['alarm']['proposal']['aligned'])
        self.assertIsNone(empty['alarm']['proposal']['iou'])
        self.assertEqual(empty['secondary'], dict(group='extra', box=RIGHT))

    def test_actual_alarm_keeps_policy_box_and_never_substitutes_primary(self):
        file = card(prediction(primary=.5, alarm=True, base=RIGHT), [LEFT])
        self.assertEqual(file['alarm'], dict(group='other', box=RIGHT))
        self.assertEqual(file['primary'], dict(group='hit', box=LEFT))

    def test_only_verified_results_are_exported_and_score_stays_frozen(self):
        rows = [prediction(), prediction(B)]
        truth = {A: [LEFT], B: []}
        expected = dict(result=breakdown(rows,truth), truth=sha(encode(truth)), predictions='pin')
        with TemporaryDirectory() as directory, \
                patch('scripts.fire_sai_review.open_predictions', return_value=([], rows)), \
                patch('scripts.fire_sai_review.truth_for', return_value=truth):
            root = Path(directory)
            (root/'results.json').write_bytes(encode(expected))
            page = root/'review.html'
            review(root, 'pin', page)
            original = page.read_bytes()
            data = original.decode().split('const images=', 1)[1].split(';', 1)[0]
            self.assertEqual(json.loads(data), [card(r,truth[r['sha']]) for r in rows])
            self.assertEqual(expected['result']['methods']['alarm']['positive_triggered'], 0)
            expected['result']['methods']['alarm']['positive_triggered'] = 1
            (root/'results.json').write_bytes(encode(expected))
            with self.assertRaises(ValueError):
                review(root, 'pin', page)
            self.assertEqual(page.read_bytes(), original)
