"""Post-hoc comparison and reference snapshots. Never run inference during a test."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import unittest

READY = all(find_spec(name) for name in ('numpy', 'PIL'))
if READY:
    from scripts import fire_extra_view as view, fire_extra_audit as audit

PIN = 'a602b2b891fb9f085c29c23776452ee1dd04aec9ef746ecd18fcf02b5a580c12'
DAYS = '1e6297c2d1a2042017692600b236fd668323ee5356c6198c810a466143bd9479'
FOG = 'e1907c4b68f803b912dfb601c7c0d111d964d6a626d5eaddef813f140811192e'
REPORT = '744ee1c12f66bdeb62b12989fa8aa12aa7d269683404fa72a064a3ef158f7b4c'
LATER = '75dd5726a226cdf9e6a463d36a7f9895e71158ceeba5a5cac5a44ba6224c3205'
ROOT = os.getenv('GA_FIRE_EXTRA_REVIEW')


@unittest.skipUnless(READY, 'Needs the image processing environment')
class TestReview(unittest.TestCase):
    def test_future_confirmation_is_separate_and_bound_to_same_point_and_stream(self):
        def sample(t, hit=True, stream='a', x=.4):
            return dict(stamp=t, t=t, screened=t == 0, alarm=hit, stream=stream,
                        box=[x, .45, x + .1, .55])

        frames = [sample(-1), sample(0, False), sample(2, stream='b'),
                  sample(20, x=.7), sample(40, False), sample(300), sample(301)]
        source = json.dumps(frames)
        self.assertEqual(list(view.later_alarms(frames)), [dict(stamp=0, delay=300, complete=True)])
        self.assertEqual(json.dumps(frames), source)
        self.assertIsNone(next(view.later_alarms(frames[:-2]+frames[-1:]))['delay'])
        self.assertFalse(next(view.later_alarms(frames[:2]))['complete'])
        frames[1]['t'] = 61
        self.assertEqual(list(view.later_alarms(frames, minute=True)), [])

    def test_archived_labels_cannot_insert_script(self):
        marker = '</script><script>alert(0)</script>'
        self.assertNotIn(marker.encode(), view.render([{'label': marker}]))

    @unittest.skipUnless(ROOT, 'Requires both full replay ledgers and GWFP')
    def test_recompute_report_using_pinned_scores(self):
        directory = Path(ROOT)
        saved = view.read(directory/'report.json', REPORT)
        rebuilt = audit.report(directory.parent, directory, PIN, DAYS)
        self.assertEqual(rebuilt, saved)
        self.assertEqual(saved['test']['views']['measures']['alarm']['clean_minute'], 0)
        self.assertEqual(saved['test']['views']['measures']['combined']['clean_minute'], 4)
        self.assertEqual(saved['background']['combined']['windows'], 24)
        follow = view.retrospective(directory, PIN, DAYS, directory/'fog_v2', FOG)
        self.assertEqual(follow, view.read(directory/'later.json', LATER))
        groups = follow['observations']
        self.assertEqual({k: len(v) for k, v in groups.items()},
                         {'fog': 18, 'control': 16, 'new': 4, 'days': 4})
        self.assertTrue(all(e['complete'] for g in groups.values() for e in g))
        self.assertEqual([e['delay'] for e in groups['new'] if e['delay']], [61])
        self.assertEqual([e['delay'] for e in groups['days'] if e['delay']], [240])
