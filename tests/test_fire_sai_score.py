"""Only synthetic inputs. No dataset, detector or application services required."""
import json
import unittest

from scripts.fire_sai_score import score


A, B, C, D = (letter * 64 for letter in 'abcd')
FULL = [0., 0., 1., 1.]
LEFT = [0., 0., .5, 1.]
RIGHT = [.5, 0., 1., 1.]


def row(sha, **fields):
    return {**dict(sha=sha, primary=.5, secondary=.5, primary_box=FULL,
                   secondary_box=FULL, alarm=True, base=FULL, visibility='detail'), **fields}


def counts(positive, low, high, empty):
    return dict(positive_triggered=positive, iou_10=low, iou_50=high, empty_triggered=empty)


class SaiScore(unittest.TestCase):
    def test_fixed_thresholds_and_independent_operating_decision(self):
        truth = {A: [FULL], B: [], C: [RIGHT, LEFT], D: []}
        predictions = [
            row(D, primary=0., secondary=0., base=None, visibility='unknown'),
            row(C, primary=.499999, secondary=.9, secondary_box=LEFT, base=FULL, visibility='limited'),
            row(B, primary_box=None, secondary=.49, alarm=False),
            row(A, primary_box=[0, 0, .1, 1], secondary_box=LEFT, alarm=False),
        ]
        result = score(truth, predictions)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result, score(truth, predictions[::-1]))
        self.assertEqual(result['unit'], 'image')
        self.assertEqual((result['images'], result['positive'], result['empty']), (4, 2, 2))
        self.assertEqual(result['methods'], dict(primary=counts(1, 1, 0, 1),
                         secondary=counts(2, 2, 2, 0), alarm=counts(1, 1, 1, 1)))
        groups = result['by_visibility']
        self.assertEqual(groups['detail'], dict(images=2, positive=1, empty=1,
            methods=dict(primary=counts(1, 1, 0, 1), secondary=counts(1, 1, 1, 0),
                         alarm=counts(0, 0, 0, 0))))
        self.assertEqual(groups['limited']['empty'], 0)
        self.assertEqual(groups['limited']['methods']['alarm'], counts(1, 1, 1, 0))
        self.assertEqual(groups['unknown']['positive'], 0)
        self.assertEqual(groups['unknown']['methods']['alarm'], counts(0, 0, 0, 1))

    def test_missing_box_and_disjoint_box_are_unlocalized_triggers(self):
        output = score({A: [RIGHT]}, [row(A, primary_box=LEFT, secondary_box=None, base=None)])
        for method in output['methods'].values():
            self.assertEqual(method, counts(1, 0, 0, 0))

    def test_require_complete_one_to_one_pairing(self):
        for truth, predictions in (
            ({}, []), ({A: []}, []), ({A: []}, [row(B)]),
            ({A: [], B: []}, [row(A), row(A)]), ({A: []}, [row(A), row(B)]),
            ({'g' * 64: []}, [row('g' * 64)]), ({A: None}, [row(A)]),
            ({A: []}, [None]), ({A: []}, {A: row(A)}),
        ):
            with self.assertRaises(ValueError):
                score(truth, predictions)
        for field in row(A):
            item = row(A)
            del item[field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                score({A: []}, [item])

    def test_reject_malformed_inputs_even_when_detector_does_not_fire(self):
        for value in (True, None, '0.5', -.01, 1.01, float('nan'), float('inf'), -float('inf')):
            for field in ('primary', 'secondary'):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    score({A: []}, [row(A, **{field: value})])
            bad = [value, 0, 1, 1]
            with self.assertRaises(ValueError):
                score({A: [bad]}, [row(A)])
        for bad in ([], [FULL], [0, 0, 1], [1, 0, .5, 1], [0, 1, 1, 1],
                    [0, 0, 1.1, 1], [0, float('nan'), 1, 1], [0, 0, 1, float('inf')]):
            for field in ('primary_box', 'secondary_box', 'base'):
                with self.subTest(field=field, value=bad), self.assertRaises(ValueError):
                    score({A: []}, [row(A, primary=0., secondary=0., alarm=False, **{field: bad})])
        for fields in (dict(alarm=1), dict(alarm='yes'), dict(visibility=' '), dict(visibility=None)):
            with self.assertRaises(ValueError):
                score({A: []}, [row(A, **fields)])
