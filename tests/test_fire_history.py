"""Offline sequence and transfer safeguards. Run with the research Python."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import cv2
    import numpy as np
    import scipy
    import torch
except ImportError as exc:
    raise unittest.SkipTest('Optional training environment required') from exc

from scripts.fire_history_views import sequence, displacement
from scripts.fire_history_features import proposals, describe
from scripts.fire_history_rank import predict, reconcile, calibrate, load
from scripts.fire_history_score import quality, summarize
from scripts.fire_history_transfer import samples
from scripts.fire_pair_data import freeze


GOOD = [.1, .1, .4, .4]
WRONG = [.6, .5, .8, .7]


def fixture():
    rows = [dict(group='west', stamp=i*300, size=[800, 480], digest=str(i), target=i==3)
            for i in range(4)]
    row = dict(group='west', stamp=900, key='3', previous=['2', '1', '0'],
               choices=[dict(box=GOOD, features=[0.])], state='ready')
    return rows, row


class HistoryExamples(unittest.TestCase):
    def test_only_earlier_views(self):
        frames, _ = fixture()
        windows = sequence(frames)
        self.assertEqual([len(w) for w in windows.values()], [1, 2, 3, 4])
        self.assertEqual([e['stamp'] for e in windows[900]], [900, 600, 300, 0])
        for change in (dict(size=[480, 800]), dict(digest='3'), dict(stamp=646)):
            edited = frames[:2] + [{**frames[2], **change}] + frames[3:]
            self.assertEqual(len(sequence(edited)[900]), 1)

    def test_mixed_views_or_clock_reversal(self):
        frames, _ = fixture()
        with self.assertRaises(ValueError):
            sequence(frames[::-1])
        frames[0]['group'] = 'east'
        with self.assertRaises(ValueError):
            sequence(frames)

    def test_no_future_or_partial_support(self):
        rows, feature = fixture()
        self.assertIn(('west', 900), reconcile(rows, [feature]))
        for change in (dict(previous=['2', '0']), dict(previous=['2', '1']),
                       dict(previous=['3', '2', '1']), dict(key='other')):
            with self.assertRaises(ValueError):
                reconcile(rows, [{**feature, **change}])
        with self.assertRaises(ValueError):
            reconcile(rows, [])
        self.assertEqual(describe([], {}), ('history', []))

    def test_small_motion_and_unobservable_motion(self):
        base = np.random.default_rng(23).integers(0, 255, (450, 600), dtype=np.uint8)
        moved = np.roll(base, (2, -3), axis=(0, 1))
        np.testing.assert_allclose(displacement(moved, base), [-3, 2], atol=.25)
        self.assertIsNone(displacement(np.roll(base, 8, axis=1), base))
        self.assertIsNone(displacement(base*0, base*0))
        self.assertIsNone(displacement(base[:300], base))

    def test_one_vote_per_head(self):
        head = [[.9, *GOOD], [.8, .12, .1, .42, .4]]
        boxes = proposals([head, [[.9, *GOOD]], [], [[.02, *WRONG]]])
        np.testing.assert_allclose(boxes, [GOOD])
        with self.assertRaises(ValueError):
            proposals([head])

    def test_threshold_is_strict_and_only_pre_onset_used_for_calibration(self):
        _, feature = fixture()
        model = dict(coefficients=[1., 0.], center=[0.], scale=[1.], cutoff=.5)
        self.assertIsNone(predict([feature], model)[0]['extra'])
        self.assertEqual(predict([feature], dict(model, cutoff=.49))[0]['extra'], GOOD)
        pre = [(dict(t=-1), feature)]*10
        more = [(dict(t=0), feature), (dict(t=-1), dict(state='unstable'))]
        self.assertEqual(calibrate(model, pre+more), [.5]*10)
        with self.assertRaises(ValueError):
            calibrate(model, pre[:-1]+more)
        with self.assertRaises(ValueError):
            predict([feature], dict(model, center=[float('nan')]))

    def test_score_distinguishes_response_and_location(self):
        def case(event, box, labels, early=False, background=False):
            p = dict(state='ready', dual=box, extra=None, combined=box, leader=box)
            return dict(event=event, p=p, boxes=labels, early=early, background=background)
        data = [case('A', WRONG, [GOOD], True), case('A', GOOD, [WRONG, GOOD]),
                case('A', GOOD, [GOOD]), case('B', WRONG, [GOOD], True),
                case('C', WRONG, [], background=True), case('C', WRONG, []),
                case('D', None, [GOOD])]
        summary = summarize(data)
        dual = summary['methods']['dual']
        self.assertEqual((summary['positive_groups'], summary['background']), (3, 1))
        self.assertEqual((dual['responses'], dual['located'], dual['matched'], dual['early']),
                         (2, 1, 2, 0))
        self.assertEqual(dual['prior_frames'], 1)
        with self.assertRaises(ValueError):
            summarize([case('X', None, [GOOD], background=True)])
        with self.assertRaises(ValueError):
            quality([0, 0, 2, 3], [GOOD])

    def test_changed_experiment_or_external_inputs_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'history').mkdir()
            freeze(root/'history'/'ranker.json', dict(sources={}))
            with self.assertRaises(ValueError):
                load(root)
            freeze(root/'inputs.json', [])
            with self.assertRaises(ValueError):
                samples(root, root)

    def test_links_reject_shifted_history_even_with_valid_adjacent_gaps(self):
        from scripts.fire_history_score import validate_history
        rows, feature = fixture()
        validate_history(rows, [feature])
        rows[0]['stamp'] = -75
        rows[1]['stamp'] = 260
        rows[2]['stamp'] = 580
        self.assertIn(('west', 900), reconcile(rows, [feature]))
        with self.assertRaises(ValueError):
            validate_history(rows, [feature])

    def test_first_minute_uses_camera_clock(self):
        from scripts.fire_history_audit import stratify
        def row(group, stamp, t, box, digest, previous):
            p = dict(state='history', dual=box, extra=None, combined=box, leader=None)
            return dict(event='same day', group=group, stamp=stamp, t=t, boxes=[box] if box else [],
                        p=p, background=t<0, previous=previous, digest=digest)
        items = [row('a', 10, -10, None, 'a0', []), row('a', 20, 0, GOOD, 'a1', []),
                 row('b', 999, -30, None, 'b0', []), row('b', 1040, 11, GOOD, 'b1', []),
                 row('b', 1340, 311, GOOD, 'b2', ['b1'])]
        strata = stratify(items, set())
        self.assertEqual(strata['views']['methods']['dual']['early'], 2)
        self.assertEqual(strata['prior_to_first_view']['background'], 1)
        self.assertEqual(strata['other_before']['background'], 1)
        self.assertEqual(strata['prior_smoke']['positive'], 1)
        self.assertEqual(strata['ready']['count'], 0)

    def test_post_score_localization_never_counts_oracle_candidates(self):
        from scripts.fire_history_audit import stage
        f = dict(choices=[dict(box=GOOD)])
        outputs = dict(state='ready', leader=WRONG, extra=None)
        self.assertEqual(stage(outputs, f, [GOOD]), 'ranking')
        self.assertEqual(stage(outputs, f, [[.41,.41,.45,.45]]), 'proposal')
        self.assertEqual(stage(dict(outputs, leader=GOOD), f, [GOOD]), 'threshold')
        self.assertEqual(stage(dict(outputs, state='unstable'), f, [GOOD]), 'unstable')
        self.assertEqual(stage(dict(outputs, extra=GOOD, leader=GOOD), f, [GOOD]), 'located')
