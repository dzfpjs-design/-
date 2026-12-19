"""No event or negative label can be inferred from a missing reference box."""
import os
from pathlib import Path
import unittest

from scripts.fire_first_appearance import analyze, matched, proposals, summarize

BOX = [.1, .1, .2, .2]


def history():
    return [dict(group='hill', part='source', key=str(i), stamp=i*60, t=(i-5)*60,
                 base=None, alarm=False, aux=.7 if i >= 5 else .1, cue=BOX if i >= 5 else None)
            for i in range(7)]


class FirstAppearance(unittest.TestCase):
    def test_pair_needs_five_complete_minutes_before_the_first_cue(self):
        rows = history()
        self.assertEqual([(kind, entry['t']) for kind, entry in proposals(rows)],
                         [('local', 0), ('local', 60), ('repeated', 60), ('after_quiet', 60)])
        for change in (dict(aux=None), dict(aux=.2), dict(base=BOX), dict(alarm=True),
                       dict(stamp=43), dict(key='3')):
            copy = history()
            copy[1].update(change)
            self.assertNotIn('after_quiet', [kind for kind, _ in proposals(copy)])

    def test_future_labels_do_not_affect_the_decision(self):
        rows = history()
        expected = list(proposals(rows))
        self.assertIsNone(matched(rows[-1], 'cue'))
        rows[-1].update(truth=[[0, 0, .5, .5]])
        self.assertFalse(matched(rows[-1], 'cue'))
        self.assertEqual(expected, list(proposals(rows)))
        stats = summarize(rows)
        self.assertEqual(stats['local']['unknown'], 1)
        self.assertEqual(stats['after_quiet']['early'], 0)
        rows[-1]['truth'] = [BOX]
        self.assertEqual(summarize(rows)['after_quiet']['early'], 1)

    def test_no_pair_across_moving_location_replay_or_clock_gap(self):
        for change in (dict(stamp=301), dict(stamp=363), dict(stamp=285), dict(key='5'),
                       dict(cue=[.8, .8, .9, .9]), dict(alarm=True), dict(base=BOX)):
            rows = history()
            rows[-1].update(change)
            self.assertFalse(any(kind != 'local' for kind, _ in proposals(rows)))
        rows = history()
        rows[-1]['group'] = 'valley'
        with self.assertRaises(ValueError):
            list(proposals(rows))

    @unittest.skipUnless(os.getenv('GA_FIRE_RESEARCH'), 'Needs the private historical archive')
    def test_reference_scores(self):
        result = analyze(Path(os.environ['GA_FIRE_RESEARCH']))
        self.assertEqual([s['first_aligned_alarm'] for s in result['challenge'].values()], [600, 60, None])
        self.assertEqual([s['frames'] for s in result['background'].values()], [381, 348, 1])
        self.assertEqual([s['frames'] for s in result['historical'].values()], [39, 7, 0])
