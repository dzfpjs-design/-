"""Synthetic tests for the offline small-plume augmentation and scoring protocol."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    import numpy as np

    from scripts import fire_micro_assess as assess
    from scripts import fire_micro_fit as fit
    from scripts import fire_micro_patch as augment
    from scripts.fire_site_data import H, SHAPE, W, checksum
except ModuleNotFoundError as exc:
    if exc.name not in ('cv2', 'torch', 'numpy'):
        raise
    raise unittest.SkipTest('Requires the offline training environment') from exc


def xyxy(x, y, r, b):
    return [x / W, y / H, r / W, b / H]


def training_rows():
    rows = [
        dict(split='train', event='event', group='east', site='hill', size=[W, H],
             stamp=1000 + t, t=t, digest=str(i), box=None)
        for i, t in enumerate((5, -300, -380, -440))
    ]
    rows[0]['box'] = xyxy(120, 80, 150, 98)
    return rows


PAIRS = {0: [(1, -4, 1), (2, 2, -3), (3, 3, -2)]}


class TrainingOnly(unittest.TestCase):
    def test_donors_are_earlier_clean_and_registered_in_the_same_view(self):
        rows = training_rows()
        data = [True] * 4
        clean = fit.site.background(rows, data)
        self.assertEqual(clean, [1, 2, 3])
        spec, = augment.plan(rows, data, PAIRS, clean)
        self.assertEqual(spec['ids'], [[0, 0, 0], [1, -4, 1], [2, 2, -3], [3, 3, -2]])
        self.assertEqual(spec['extent'], [116, 76, 154, 102])
        self.assertEqual(spec['small'], [9, 13])
        for i, changes in [
            (0, dict(split='valid')), (2, dict(split='days')), (0, dict(t=-1)),
            (1, dict(stamp=1006)), (2, dict(stamp=700)), (3, dict(stamp=699)),
            (1, dict(site='other')), (2, dict(event='other')), (3, dict(group='west')),
            (3, dict(size=[W, H + 1])), (2, dict(box=rows[0]['box'])),
            (3, dict(digest=rows[0]['digest'])),
        ]:
            changed = deepcopy(rows)
            changed[i].update(changes)
            with self.subTest(i=i, changes=changes), self.assertRaises(ValueError):
                list(augment.plan(changed, data, PAIRS, clean))
        for j in range(4):
            with self.assertRaises(ValueError):
                list(augment.plan(rows, [None if i == j else True for i in range(4)], PAIRS, clean))
        for dx in (21, -21, 1.0, True):
            with self.assertRaises(ValueError):
                list(augment.plan(rows, data, {0: [(1, dx, 0), *PAIRS[0][1:]]}, clean))

    def test_background_uses_first_event_time_and_rejects_unlisted_donor(self):
        rows = training_rows()
        # Earlier onset in a different direction makes the -300 donor too late.
        rows.append(dict(rows[0], group='west', stamp=950, t=0, digest='west'))
        data = [True] * len(rows)
        clean = fit.site.background(rows, data)
        self.assertEqual(clean, [2, 3])
        with self.assertRaises(ValueError):
            list(augment.plan(rows, data, PAIRS, clean))
        self.assertEqual(list(augment.plan(rows, data, {0: PAIRS[0][1:]}, clean)), [])

    def test_unusable_geometry_abstains(self):
        for box in (xyxy(4, 80, 20, 98), xyxy(8, 80, 13, 98),
                    xyxy(120, 80, 382, 98), xyxy(5, 80, 35, 98)):
            rows = training_rows()
            rows[0]['box'] = box
            self.assertEqual(list(augment.plan(rows, [True] * 4, PAIRS, [1, 2, 3])), [])

    def test_integer_placement_odd_padding_and_separate_axis_scales(self):
        box = xyxy(120, 80, 150, 98)
        area = [116, 76, 154, 102]
        plain, place = augment.targets(box, area, (3, -2), (26, 38))
        self.assertEqual(place, [113, 78, 151, 104])
        np.testing.assert_allclose(plain, xyxy(117, 82, 147, 100))
        small, place = augment.targets(box, area, (3, -2), (9, 13))
        self.assertEqual(place, [125, 86, 138, 95])
        shifted = xyxy(125 + 4*13/38, 86 + 4*9/26, 125 + 34*13/38, 86 + 22*9/26)
        np.testing.assert_allclose(small, shifted)
        with self.assertRaises(ValueError):
            augment.targets(box, area, (134, 0), (9, 13))

    def test_taper_removes_channel_offsets_but_preserves_center(self):
        residual = np.full((9, 11, 2), (19, -12), dtype=np.float32)
        residual[0, 0] = [180, 212]
        residual[1:8, 1:10] += [40, -10]
        result = augment.softened(residual, 2)
        np.testing.assert_array_equal(result[[0, -1]], 0)
        np.testing.assert_array_equal(result[:, [0, -1]], 0)
        np.testing.assert_array_equal(result[1, 5], [20, -5])
        np.testing.assert_array_equal(result[2, 5], [40, -10])

    def test_paste_does_not_rescale_background_or_mutate_source(self):
        rows = training_rows()
        old = [np.full((H, W), i, np.uint8) for i in (60, 70, 80)]
        blank = np.zeros(SHAPE, dtype=np.uint8)
        blank[:, :, :2] = [100, 125]
        blank[300:, :, 0] = 67
        base = augment.combine(blank, old, np.zeros((1, 1, 2)), [0, 0, 1, 1])
        images = [base.copy() for _ in range(3)] + [base]
        images[0][:, :, :2] += 13
        images[0][80:98, 120:150, :2] += np.array([80, 40], np.uint8)
        images[1][:, :, :2] -= 10
        for im in images:
            im.setflags(write=False)
        spec, = augment.plan(rows, images, PAIRS, [1, 2, 3])
        for small in (False, True):
            box, pos, sham = augment.composite(spec, rows, images, old, small)
            expected, (x, y, r, b) = augment.targets(rows[0]['box'], spec['extent'], (3, -2),
                                                       (9, 13) if small else (26, 38))
            np.testing.assert_allclose(box, expected)
            np.testing.assert_array_equal(sham, base)
            outside = np.ones((H, W), bool)
            outside[y:b, x:r] = False
            np.testing.assert_array_equal(pos[:, :, :2][outside], base[:, :, :2][outside])
            np.testing.assert_array_equal(pos[(y+b)//2, (x+r)//2, :2], [180, 165])
            # Recomputed features may change in a blur halo, never on the far side.
            self.assertTrue(np.any(pos[:, :, 2:] != base[:, :, 2:]))
            np.testing.assert_array_equal(pos[200:], base[200:])

    def test_training_set_keeps_each_source_weight_and_sham_scope(self):
        rows = training_rows()
        rows.append(dict(rows[0], t=60, digest='late'))
        pools = [[0], [4], [1, 2, 3]]
        data = [True] * 5
        schedule = list(augment.plan(rows, data, PAIRS, pools[2]))
        generated = (xyxy(10, 20, 30, 35), np.array([1]), np.array([2]))
        with patch.object(fit, 'composite', return_value=generated) as render, patch('builtins.print'):
            batch, index = fit.training_set(rows, data, pools, PAIRS, schedule, str, 'reduced')
            self.assertEqual(render.call_args.args[-2:], ('3', True))
            with self.assertRaises(ValueError):
                fit.training_set(rows, data, pools, PAIRS, schedule * 2, str, 'paste')
            with self.assertRaises(ValueError):
                fit.training_set(rows, data, pools, PAIRS, schedule, str, 'unknown')
        aug, images, selected, choices = batch
        self.assertEqual(aug[5:], [{'box': generated[0]}, {'box': None}])
        self.assertEqual(selected, [[0, 5], [4, 4], [1, 2, 3]])
        self.assertEqual(choices, {**PAIRS, 5: [(6, 0, 0)]})
        self.assertEqual(len(data), 5)
        self.assertEqual(index[0]['positive'], checksum(images[5].tobytes()))
        self.assertEqual(index[0]['sham'], checksum(images[6].tobytes()))


MATCH = [.1, .2, .19, .31]
MISS = [.6, .7, .69, .81]
BASE = dict(good=True, cue=None, follow=False, alarm=False, weak=False)


def prediction(score=.8, plain=MISS, voted=MATCH):
    first = dict(score=score, box=plain)
    return dict(plain=first, voted=dict(score=score, box=voted),
                peaks=[first, dict(score=score / 2, box=MATCH)])


def item(group, stamp, candidate, **changes):
    base = {**BASE, **changes}
    row = dict(group=group, stamp=stamp, current=base['cue'], weak=base['weak'],
               alarm=base['alarm'], follow=base['follow'], t=stamp, lag=stamp, before=stamp <= -300,
               boxes=[MATCH] if stamp >= 0 else [], candidates=dict.fromkeys(assess.NETS, candidate))
    for method, (_, mode) in assess.METHODS.items():
        row[method] = assess.evaluate(base, candidate, .5, mode)
    return row


class Assessment(unittest.TestCase):
    def test_event_clock_counts_edge_once_and_distinguishes_center_from_overlap(self):
        tiny = prediction(plain=[.135,.235,.145,.245])
        tiny['peaks'] = tiny['peaks'][:1]
        rows = [item('a', 0, prediction()), item('b', 0, tiny), item('c', 0, None),
                item('a', 60, prediction(plain=MATCH)), item('d', 60, prediction(plain=MATCH)),
                item('d', 61, prediction(plain=MATCH))]
        for row in rows:
            row['event'] = 'one' if row['group'] in ('a','d') else 'two'
        report = assess.onset(rows)
        self.assertEqual((report['events'], report['frames'], report['edge_frames']), (2,3,2))
        self.assertEqual(report['proposals_before_60']['history'],
                         dict(unavailable=1, first=0, other=1, center_only=1, outside=0))
        self.assertEqual(report['methods']['history'], dict(before=0, added_at_60=1, inclusive=1))
        self.assertFalse(report['acceptance'] or report['field_evidence'])

    def test_supplements_only_complete_good_unclaimed_images(self):
        pred = prediction()
        for changes in (dict(good=False), dict(alarm=True), dict(follow=True), dict(cue=MISS)):
            base = {**BASE, **changes}
            decision = assess.evaluate(base, pred, .5, 'voted')
            self.assertEqual(decision, dict(ready=True, total=base['cue'], extra=None))
        self.assertEqual(assess.evaluate(BASE, None, .5, 'voted'),
                         dict(ready=False, total=None, extra=None))
        self.assertEqual(assess.evaluate(BASE, pred, .5, 'plain')['extra'], MISS)
        self.assertEqual(assess.evaluate(BASE, pred, .5, 'voted')['extra'], MATCH)
        for score in (.5, .5 + assess.report.MARGIN):
            self.assertIsNone(assess.evaluate(BASE, prediction(score), .5, 'plain')['extra'])
        broad = prediction(voted=[0., 0., .9, .8])
        self.assertIsNone(assess.evaluate(BASE, broad, .5, 'voted')['extra'])

    def test_mismatched_peak_or_voted_confidence_cannot_change_decisions(self):
        changed = prediction()
        changed['peaks'] = changed['peaks'][::-1]
        with self.assertRaises(ValueError):
            assess.evaluate(BASE, changed, .5, 'plain')
        changed = prediction()
        changed['voted']['score'] = .7
        with self.assertRaises(ValueError):
            assess.evaluate(BASE, changed, .5, 'voted')

    def test_proposal_ceiling_is_distinct_from_first_peak_and_clean_views(self):
        rows = [item('A', 0, prediction()), item('A', 18, prediction()),
                item('B', 0, None), item('C', 59, prediction(.4)),
                item('D', 8, None, cue=MATCH)]
        before = [item('A', -30, None, follow=True), item('D', -90, prediction(.3))]
        result = assess.stats(rows, before + rows)
        self.assertEqual(result['n'], 5)
        self.assertEqual(result['current'], dict(located=1, views=1, indicated=1))
        for key in assess.NETS:
            # All three model proposals can cover the target, including one below cutoff.
            self.assertEqual(result['proposals'][key], dict(ready=3, one=0, twenty=3, refined=3))
            self.assertEqual(result['methods'][key],
                             dict(located=1, views=1, indicated=3, clean_views=1))
            self.assertEqual(result['methods'][key + '_vote'],
                             dict(located=3, views=2, indicated=3, clean_views=1))

    def test_camera_zero_and_event_zero_are_independent(self):
        rows, labels = [], []
        for i, (group, stamp, t, status) in enumerate([
            ('a', 700, -300, None), ('a', 1000, 0, 'annotated'),
            ('a', 1060, 60, 'annotated'), ('b', 1061, 0, 'annotated'),
            ('b', 1081, 20, 'excluded'),
        ]):
            frame = dict(group=group, stamp=stamp, digest=str(i), watch='watch')
            rows.append(frame)
            labels.append(dict(frame, event='incident', t=t, box=MATCH if status else None,
                               box_status=status))
        sets = {name: (None, rows if name == 'timeline' else []) for name in ('timeline', 'additional', 'days')}
        tables = {name: {k: [prediction() for _ in group] for k in assess.NETS}
                  for name, (_, group) in sets.items()}
        limits = dict.fromkeys(assess.NETS, .5)
        with patch.object(assess, 'external', return_value=([], [])), patch.object(
            assess.report, 'original', side_effect=lambda folder, name, group: [dict(BASE, sha='watch')] * len(group)
        ):
            args = sets, tables, limits, labels, Path('.'), None
            findings = assess.summary(assess.cases(*args))
            self.assertEqual([findings[k]['n'] for k in ('strict', 'edge', 'event', 'all', 'before')],
                             [2, 1, 1, 3, 1])
            labels[1]['digest'] = 'changed'
            with self.assertRaises(ValueError):
                assess.cases(*args)

    def test_extra_work_is_grouped_per_view_at_the_five_minute_boundary(self):
        rows = [item('a', 601, prediction()), item('a', 300, prediction(), weak=True),
                item('a', 0, prediction()), item('b', 1, prediction()),
                item('b', 500, prediction(), alarm=True)]
        result = assess.workload(rows)
        self.assertEqual((result['n'], result['alarms']), (5, 1))
        for counts in result['methods'].values():
            self.assertEqual(counts, dict(added=4, novel=3, runs=3))

    def test_device_comparison_distinguishes_raw_and_guarded_threshold_changes(self):
        a, b = {}, {}
        limits = dict.fromkeys(assess.NETS, .5)
        for split in assess.SPLITS:
            a[split] = {k: [] for k in assess.NETS}
            b[split] = {k: [] for k in assess.NETS}
        near = .5 + assess.report.MARGIN / 2
        for key in assess.NETS:
            a['timeline'][key] = [None, prediction(.5), prediction(.49), prediction()]
            b['timeline'][key] = [None, prediction(near), prediction(.51, plain=MATCH),
                                  prediction(voted=MISS)]
        for counts in assess.compare(a, b, limits).values():
            self.assertEqual({k: v for k, v in counts.items() if k != 'score'},
                             dict(n=3, raw=2, guarded=1, plain=1, voted=1))
            self.assertAlmostEqual(counts['score'], .02)
        key = assess.NETS[0]
        a['timeline'][key][0] = prediction()
        with self.assertRaises(ValueError):
            assess.compare(a, b, limits)
        a['timeline'][key].pop(0)
        with self.assertRaises(ValueError):
            assess.compare(a, b, limits)


if __name__ == '__main__':
    unittest.main()
