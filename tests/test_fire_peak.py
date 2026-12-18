"""Pure synthetic checks for the offline smoke reviewer, with no camera or model files."""
from importlib.util import find_spec
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

READY = all(find_spec(k) for k in ('numpy', 'torch', 'cv2', 'PIL'))
if READY:
    import numpy as np
    from scripts import fire_peak_inputs as inputs, fire_peak_train as train, fire_peak_eval as scoring
    from scripts import fire_peak_transfer as transfer, fire_peak_results as results

BOX = [.2, .3, .3, .4]
OTHER = [.6, .5, .7, .6]
POLICY = dict(joint=dict(cutoff=1., scale=1.2, epoch=4))


def sequence():
    return [dict(group='one', site='hill', stamp=i*30, digest=str(i), file=f'{i}.jpg',
                 size=[900, 600]) for i in range(12)]


def decision():
    return dict(score=2., send=True, box=BOX, adjusted=train.adjust(BOX, 1.2))


def record(group, t):
    return dict(group=group, key=f'{group}/{t}', stamp=1000+t, seconds=t, base=None,
                decisions=dict(joint=decision()), truth=[BOX] if t>=0 else [],
                kind='annotated' if t>=0 else 'pre_onset')


@skipUnless(READY, 'Needs CPU vision and PyTorch')
class PeakTests(TestCase):
    def test_history_is_causal_unique_and_bounded(self):
        seq = sequence()
        seq[11]['stamp'] = -1  # Never consult a later exposure.
        ids = list(range(0, 11, 2))
        self.assertEqual(transfer.inputs(seq, 10), ids)
        self.assertEqual(transfer.inputs(seq, 9), [])
        for change in (dict(group='two'), dict(size=[901, 600]), dict(digest='2'), dict(stamp=89)):
            bad = sequence()
            bad[4].update(change)
            self.assertEqual(transfer.inputs(bad, 10), [])
        for stamps, expected in (([0, 30, 180, 270, 330, 480], ids),
                                 ([0, 30, 180, 270, 331, 481], []),  # Total > 480, each gap valid.
                                 ([0, 30, 181, 270, 330, 480], []),
                                 ([0, 30, 180, 270, 330, 359], [])):
            for i, stamp in zip(ids, stamps):
                seq[i]['stamp'] = stamp
            self.assertEqual(transfer.inputs(seq, 10), expected)

    def test_originals_reject_duplicate_bytes_reversal_and_labels(self):
        for change in (dict(digest='0'), dict(stamp=0), dict(truth=[BOX])):
            rows = sequence()
            rows[1].update(change)
            with patch.object(transfer, 'read', return_value=rows), self.assertRaises(ValueError):
                transfer.records(Path('.'))

    def test_local_peaks_suppress_neighbors_but_keep_boundary_and_fourth_reference(self):
        plane = np.zeros((5, inputs.clips.H//4, inputs.clips.W//4), dtype=np.float32)
        plane[0, 0, [0, 11, 12, 24, 36]] = [9, 8, 7, 5, 4]
        peaks = inputs.compete(plane)
        self.assertEqual([p['cell'] for p in peaks], [[0, 0], [12, 0], [24, 0]])
        self.assertEqual([p['contrast'] for p in peaks], [5, 3, 1])
        self.assertEqual([p['margin'] for p in peaks], [2, -2, -4])
        plane[1, 0, 0] = np.nan
        with self.assertRaises(ValueError):
            inputs.compete(plane)

    def test_training_never_treats_missing_smoke_boxes_as_negatives(self):
        peaks = dict(peaks=[dict(box=b, score=1.) for b in (BOX, OTHER, OTHER)])
        cases = [(dict(t=t, box=BOX if t>=0 else None), peaks, ['hit', 'a', 'b'])
                 for t in (60, 61, -300)]
        self.assertEqual(train.sets(cases), [['hit'], ['hit'], [], ['hit'], ['a', 'b']])
        for t in (-299, 0, 61):
            with self.assertRaises(ValueError):
                train.sets([(dict(t=t, box=None), peaks, [1, 2, 3])])

    def test_only_eligible_frames_can_add_boxes_and_cutoff_is_strict(self):
        skipped = [dict(key=s, state=s, peaks=[]) for s in ('history', 'unstable')]
        inputs.check(Path('.'), skipped, skipped)
        with self.assertRaises(ValueError):
            inputs.check(Path('.'), skipped, skipped[::-1])
        candidate = dict(box=BOX, contrast=1., margin=0., crowd=1, score=1.)
        live = [dict(key=str(i), state='ok', peaks=[candidate]*3) for i in range(2)]
        cfg = dict(patch=POLICY['joint'])
        with patch.object(train, 'predict', return_value=[[1., 0., 0.], [1.01, 0., 0.]]):
            rows = scoring.run_batch(skipped+live, [0, 0], cfg, {4: None}, 'cpu')
        self.assertEqual([r['decisions'] for r in rows[:2]], [{}, {}])
        self.assertEqual([r['decisions']['patch']['send'] for r in rows[2:]], [False, True])
        row = dict(rows[-1], base=OTHER, alarm=True)
        self.assertEqual(scoring.report_signal(row, 'patch'), OTHER)
        self.assertEqual(results.signal(row, 'alarm'), OTHER)
        with self.assertRaises(ValueError):
            scoring.run_batch(skipped, [0], cfg, {}, 'cpu')

    def test_join_rejects_stale_evidence_order_and_policy_changes(self):
        seq = sequence()
        detector = dict(key='10', alarm=True, score=.5, base=OTHER)
        proposal = dict(key='10', refs=['0', '2', '4', '6', '8'], state='ok', decisions=dict(joint=decision()))
        label = dict(seq[10], truth=[BOX], annotation_state='annotated')
        source = dict(digest='10')
        args = [detector, proposal, label, source]
        results.validate(seq, 10, *args, POLICY)
        for index, change in ((0, dict(base=None)), (0, dict(alarm=False)), (1, dict(key='9')),
                              (1, dict(refs=proposal['refs'][::-1])), (1, dict(state='unstable')),
                              (1, dict(decisions=dict(joint=dict(decision(), score=1.)))),
                              (2, dict(truth=[])), (2, dict(stamp=1)), (3, dict(digest='0'))):
            bad = args.copy()
            bad[index] = dict(args[index], **change)
            with self.assertRaises(ValueError):
                results.validate(seq, 10, *bad, POLICY)

    def test_unique_views_endpoint_prior_alert_and_episode_gap(self):
        rows = [record('a', 0), record('a', 30), record('b', 60), record('c', -10),
                record('c', 5), record('d', 61)]
        counts = scoring.summarize(rows, 'joint')
        self.assertEqual((counts['early_views'], counts['localized'], counts['full']), (3, 3, 4))
        self.assertEqual((counts['center_early_clean'], counts['localized_early_clean']), (1, 1))
        spans = [record('a', 0), record('a', 300), record('a', 601), record('b', 300)]
        spans[1]['base'] = OTHER
        self.assertEqual(scoring.episodes(spans, 'joint'), dict(total=4, frames=4, intervals=3, added=2))

    def test_missing_truth_is_unscored_and_adjacent_pairs_count_a_weak_photo_once(self):
        quiet = dict(record('a', 0), digest='0', truth=[], kind='insufficient', score=.4)
        weak = dict(record('a', 1), digest='1', kind='weak', score=.1, aux=.5, secondary=BOX)
        rows = [quiet, weak, dict(quiet, digest='2'), dict(weak, digest='3', group='b')]
        self.assertEqual(results.priority(rows), dict(adjacent=2, pairs=2, photos=1, segments=1,
                                                      annotated=1, center=1, overlap=1))
        counts = results.stats(rows, 'joint')
        self.assertEqual((counts['sent'], counts['segments_hit'], counts['unscored_signals']), (2, 2, 2))
