"""Image aliases, split safety, time windows, and the optional sealed archive."""
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_identity_guard as guard


def exposure(day='20190610', camera='bh-w', stamp=10, digest='frame-a'):
    return dict(group=day + '_FIRE_' + camera, view=camera, stamp=stamp, digest=digest)


def audit_case(train, valid, day='20190610', view='bh-w'):
    name = day + '_Pauma_' + view
    v = dict(group=name, split='manifest', view=view, onset=9, fire=day + '_Pauma', linked=None)
    frames = [dict(group=name, fire_id=v['fire'], view=view, onset=9, timestamp=stamp,
                   sha256=digest) for stamp, digest in [(10, 'jpeg'), (70, 'frame-b')]]
    indexes = {'net1': dict(train=guard.identity_index(train), valid=guard.identity_index(valid))}
    return guard.partition([v], {name: frames}, indexes)[0]


class IdentityGuard(TestCase):
    def test_same_instant_alias_with_new_name_bytes_and_onset(self):
        r = audit_case([exposure()], [])
        self.assertFalse(r['eligible'])
        self.assertEqual(r['reasons'], ['train_date', 'train_exposure', 'train_scene'])
        self.assertEqual(r['by_version']['net1']['train']['exposure'], 1)

    def test_training_reference_is_an_exposure_too(self):
        cases = [dict(group='20190610_FIRE_bh-w', event='20190610', split='train',
                      current=dict(file='a', stamp=90, digest='later'),
                      reference=dict(file='b', stamp=10, digest='jpeg'))]
        records = list(guard.inputs(cases, 'net1', 'train'))
        self.assertEqual([r['side'] for r in records], ['current', 'reference'])
        self.assertEqual(audit_case(records, [])['by_version']['net1']['train']['digest'], 1)
        with self.assertRaises(ValueError):
            list(guard.inputs(cases, 'net1', 'valid'))

    def test_one_reused_image_excludes_entire_group_across_dates(self):
        r = audit_case([exposure(day='20200101', camera='other', digest='frame-b')], [])
        self.assertEqual(r['reasons'], ['train_digest'])
        self.assertFalse(r['eligible'])

    def test_validation_scene_another_view_and_same_camera_on_new_day(self):
        same = audit_case([], [exposure(stamp=1234)])
        self.assertEqual(same['reasons'], ['valid_date', 'valid_scene'])
        self.assertEqual(audit_case([], [exposure(camera='other')])['reasons'], ['valid_date'])
        self.assertTrue(audit_case([], [exposure(day='20190612', stamp=200)])['eligible'])

    def test_version_and_partition_are_mandatory_when_scope_is_not_recognized(self):
        for split, version in [('combined', None), ('manifest', 'unknown')]:
            with self.assertRaises(ValueError):
                guard.eligible_groups('unused', split, version)
        with self.assertRaises(ValueError):
            guard.partition([], {}, {'net1': {'train': {}}})
        with self.assertRaises(ValueError):
            guard.eligible_groups(__file__, 'manifest')

    def test_zero_boundary_prior_and_missing_observation(self):
        details = [dict(group=str(i), prior=dict.fromkeys(guard.METHODS, prior),
                        seconds=dict.fromkeys(guard.METHODS, t))
                   for i, (t, prior) in enumerate([(0, False), (59.9, True), (60, False),
                                                    (60, True), (61, False), (None, False)])]
        names = {d['group'] for d in details}
        result = guard.summarize(details, names)
        self.assertEqual(result['n'], 6)
        for counts in result['methods'].values():
            self.assertEqual(counts, dict(prior=2, at_60=2,
                strict=dict(total=2, without_prior=1, with_prior=1),
                inclusive=dict(total=4, without_prior=2, with_prior=2)))
        with self.assertRaises(ValueError):
            guard.summarize(details * 2, names)
        with self.assertRaises(ValueError):
            guard.summarize(details, names | {'missing'})
        details[0]['seconds'][guard.METHODS[0]] = float('nan')
        with self.assertRaises(ValueError):
            guard.summarize(details, names)


@skipUnless(os.getenv('GA_FIRE_RESEARCH'), 'Requires private research archives')
class SealedArchive(TestCase):
    def test_screened_cohorts_and_legacy_scores(self):
        root = Path(os.environ['GA_FIRE_RESEARCH']).resolve()
        folder = root / '事故核对/隔离审计'
        path = folder / 'eligibility.json'
        catalog = json.loads(guard.checked(path, guard.ELIGIBILITY))
        scores = json.loads(guard.checked(folder / 'scores.json', guard.SCORES))
        self.assertEqual(scores['eligibility'], guard.ELIGIBILITY)
        self.assertEqual(len(catalog['rows']), 164)
        for split, n in zip(guard.SPLITS, (95, 11, 22)):
            groups = guard.eligible_groups(path, split)
            self.assertEqual(len(groups), n)
            self.assertEqual(groups, guard.eligible_groups(path, split, 'net1') &
                             guard.eligible_groups(path, split, 'fine1'))
        self.assertNotIn('20190610_Pauma_bh-w-mobo-c', guard.eligible_groups(path, 'manifest'))
        legacy = json.loads(guard.checked(root / '事故核对/WFIGS-geo/responses-with-history.json',
                                          guard.ORIGINAL))
        for key, count in [('all', 95), ('consistent', 33), ('single', 21)]:
            split = scores['cohorts'][key]
            self.assertEqual(split['screened']['n'], count)
            old = legacy[key]
            self.assertEqual(split['original']['n'], old['n'])
            for method, counts in split['original']['methods'].items():
                self.assertEqual(counts['inclusive']['total'], old['responses'][method][0])
                self.assertEqual(counts['inclusive']['without_prior'],
                                 old['first_minute_without_prior'][method])
                self.assertEqual(counts['prior'], old['triggered_before'][method])
        metrics = scores['cohorts']['consistent']['screened']
        self.assertEqual((metrics['strict_observed'], metrics['inclusive_observed']), (30, 33))
        self.assertEqual([metrics['methods'][m]['strict']['without_prior']
                          for m in guard.METHODS], [0, 0, 0, 0, 1])
