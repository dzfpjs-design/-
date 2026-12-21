import os
from pathlib import Path
import unittest

from scripts import fire_cite_disputes as trial, fire_cite_origin_check as original
from scripts import fire_cite_early_alert as early


class ExposureChecks(unittest.TestCase):
    def test_missing_or_multiple_targets_are_not_hits_or_known_false_alarms(self):
        box = [.11,.24,.31,.45]
        self.assertEqual(early.localize(box, [])['status'], 'no_reference')
        self.assertEqual(early.localize(box, [box, box])['status'], 'ambiguous')
        self.assertEqual(early.localize(box, [box])['status'], 'aligned')
        self.assertEqual(early.localize(box, [[.5,.6,.7,.8]])['status'], 'low_overlap')
        for invalid in [None, [0,0,0,1], [0,0,.5,1.5]]:
            with self.assertRaises(ValueError):
                early.localize(invalid, [box])

    def test_never_skip_the_middle_of_a_bracket(self):
        row = dict(human=dict(L=60, R=180, group_first=0, group_last=240),
                   frames=[dict(epoch=i) for i in range(0, 241, 60)])
        self.assertEqual(trial.neighbors(row), dict(before=0, L=1, middle=2, R=3, after=4))
        row['human'].update(group_first=60, group_last=180)
        self.assertEqual(trial.neighbors(row), dict(L=1, middle=2, R=3))
        for times in ([60, 60, 180], [60, 120, 100, 180], [60, 80, 90, 180], [60, 181]):
            with self.subTest(times=times), self.assertRaises(ValueError):
                trial.neighbors(dict(human=dict(L=60, R=times[-1], group_first=60, group_last=200),
                                     frames=[dict(epoch=i) for i in times]))

    def test_mask_contains_every_box_and_matching_preserves_ambiguity(self):
        a, b = (0, 0, 4, 2), (1, 0, 5, 2)
        self.assertIsNone(trial.envelope([]))
        self.assertEqual(trial.envelope([a, b]), (0, 0, 5, 2))
        self.assertEqual(trial.matching([None, a], [a, b]), [[1, 0], [1, 1]])
        self.assertEqual(trial.matching([a], [(0, 0, 2, 2)]), [[0, 0]])
        self.assertFalse(trial.matching([a], [(0, 0, 1, 2)]))

    def test_direct_and_intermediate_tracks_must_agree_without_duplicates(self):
        frames = {i: dict(sha=i) for i in range(5)}
        direct = dict(supported=[1, 2])
        edges = [dict(supported=x) for x in ([0, 1], [1, 3], [3, 2], [2, 0])]
        self.assertTrue(trial.chain(edges, frames, direct))
        for pair in (None, [0, 2], [1, 3]):
            self.assertFalse(trial.chain(edges, frames, dict(supported=pair)))
        self.assertFalse(trial.chain(edges[:-1], frames, direct))
        for pair in (None, [0, 2]):
            self.assertFalse(trial.chain([*edges[:2], dict(supported=pair), edges[-1]], frames, direct))
        frames[3]['sha'] = frames[2]['sha']
        self.assertFalse(trial.chain(edges, frames, direct))

    @unittest.skipUnless(os.getenv('GA_FIRE_DISPUTES_ROOT'), 'Requires private opened archive')
    def test_pinned_opened_photos_and_reproduction(self):
        from scripts.fire_tube_boxes import read
        root = Path(os.environ['GA_FIRE_DISPUTES_ROOT'])
        folder = root/'首烟分歧与原图复核-0214'
        result = trial.verified_json(folder/'evidence.json', original.EVIDENCE)
        plan = trial.verified_json(folder/'plan.json', result['plan'])
        raw, _, tables, paired, selected = trial.load(root)
        for name, pin in plan['code'].items():
            self.assertEqual(trial.digest((Path(trial.__file__).parent/name).read_bytes()), pin)
        for name, data, pin in [('相邻标注', False, trial.ADJACENT), ('区间标注', True, trial.INTERIOR)]:
            targets = {k:v for k,v in selected.items() if (v['side']=='middle') == data}
            self.assertEqual(len(trial.adjacent(folder/name, targets, pin)), len(targets))
        rows = result['records']
        self.assertEqual(paired.keys(), rows.keys())
        self.assertEqual(len(rows), 109)
        self.assertEqual(sum(len(v['observations']) for v in rows.values()), 486)
        for k, row in rows.items():
            self.assertEqual(row['disputed'], bool(paired[k]['L']))
            self.assertEqual(row['observations'], plan['cohort'][k]['observations'])
            self.assertEqual(trial.neighbors(tables[k][0]).keys(), row['observations'].keys())
            for exposure in row['observations'].values():
                read(raw, exposure)
        disputed = [k for k, row in rows.items() if row['disputed']]
        self.assertEqual(len(disputed), 69)
        self.assertEqual(sum(bool(rows[k]['direct']['supported']) for k in disputed), 48)
        self.assertEqual(sum(rows[k]['chain'] for k in disputed), 17)
        for n in [4, 5]:
            key = next(k for k in disputed if rows[k]['chain'] and len(rows[k]['observations']) == n)
            _, checks = trial.measure((key, raw, rows[key]['observations']))
            self.assertTrue(checks['chain'])
            self.assertEqual(checks['direct']['supported'], rows[key]['direct']['supported'])
        for data in (plan, result):
            for k in trial.baseline.OFFLINE:
                self.assertIs(data[k], False)
        originals = trial.verified_json(folder/'originals.json',
            '37cc8b7a14c78503eb10edb97491f13ec81fe66115dff66e00ab9c2c034cf7e3')
        self.assertEqual(originals['source'], original.EVIDENCE)
        self.assertEqual(len(originals['frames']), 218)
        self.assertTrue(all(f['closest'] for f in originals['frames'].values()))
        original.verify(root, folder, download=False)

    @unittest.skipUnless(os.getenv('GA_FIRE_DISPUTES_ROOT'), 'Requires private opened archive')
    def test_first_alert_is_located_on_its_own_exposure(self):
        root = Path(os.environ['GA_FIRE_DISPUTES_ROOT'])
        folder = root/'首烟分歧与原图复核-0214'
        data = trial.verified_json(folder/'early.json',
            '14a7c721e2faafe4f5d749dd3718ddbc533af8c6d24e048bce17577e4ab6c689')
        plan = trial.verified_json(folder/'early-plan.json', data['plan'])
        self.assertEqual(len(plan['extra']), 14)
        self.assertEqual(len(data['records']), 29)
        self.assertEqual(len({v['image']['sha'] for v in data['records']}), 23)
        self.assertEqual(data['summary']['temporal'], dict(aligned=3,low_overlap=3,no_reference=1))
        self.assertEqual(data['summary']['smokeynet'], dict(low_overlap=1,no_reference=12))
        for obj in (data,plan):
            for name in trial.baseline.OFFLINE:
                self.assertIs(obj[name], False)
        early.run(root,folder)
