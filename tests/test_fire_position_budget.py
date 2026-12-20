import unittest

from scripts import fire_position_budget as budget


A = [.1, .1, .2, .2]
B = [.48, .2, .58, .3]
C = [.48, .2, .60, .3]
D = [.75, .6, .85, .72]


def crops():
    return [[(0., None)] * 3 for _ in range(4)]


def sample(views, shown=None):
    base = shown or []
    pool = budget.proposals(views, base)
    return dict(meta=dict(group='one', stamp=0), part='archive', pool=pool,
                picks=budget.choose(pool, base), base=base)


class PositionBudgetTest(unittest.TestCase):
    def test_only_prior_small_clear_alarms_occupy_space(self):
        result = dict(box=A, smoke_probability=.9, category='alert', alarm=True,
                      visibility='detail', signal_missing=False, view_changed=False,
                      observation_issue=None, follow_up_box=A, other_primary=[dict(box=D, score=.8)],
                      secondary_box=D, secondary_score=.6)
        self.assertEqual([x['box'] for x in budget.existing(result)], [A, D])
        for key, value in [('visibility', 'limited'), ('view_changed', True), ('category', 'broad'),
                           ('follow_up_box', B), ('alarm', False), ('observation_issue', 'stale')]:
            self.assertFalse(budget.existing(dict(result, **{key: value})))

    def test_same_extra_budget_at_cutoff_excludes_occupied_and_unused_head(self):
        views = crops()
        views[0] = [(.99, A), (.4999, B), (.95, B)]
        views[1][0] = (.50, C)
        row = sample(views, [dict(box=A, score=.9)])
        self.assertEqual(len(row['pool']), 1)
        self.assertEqual(set(row['picks']), set(budget.METHODS))
        for pick in row['picks'].values():
            self.assertEqual(pick['box'], C)
        self.assertEqual(sample(crops())['picks'], {})

    def test_overlapping_views_and_seam_do_not_multiply_review_locations(self):
        views = crops()
        views[0] = [(.79, C), (.78, B), (0, None)]
        views[1][0] = (.65, B)
        views[3][0] = (.95, D)
        picks = sample(views)['picks']
        self.assertEqual(picks['highest']['box'], D)
        self.assertEqual(picks['dual_first']['box'], C)
        self.assertEqual(picks['supported']['box'], B)
        self.assertTrue(.58 < picks['fused']['box'][2] < .59)

    def test_repeated_location_is_comparison_only_and_cannot_walk(self):
        def move(i):
            return [v + i*.02 if j % 2 == 0 else v for j, v in enumerate(A)]
        rows = [('x', 0, A, 0), ('x', 300, move(1), 1), ('x', 450, move(2), 0),
                ('y', 450, A, 1), ('x', 1000, A, 1)]
        self.assertEqual(budget.repeats(rows), dict(repeat_300s=1, repeat_hits=1))

    def test_unscored_and_malformed_frames_fail_validation(self):
        with self.assertRaises(ValueError):
            budget.proposals(crops()[:3], [])
        for item in [(float('nan'), A), (.8, A[::-1]), (True, C), (.9, [0, 1, 2, 3])]:
            views = crops()
            views[2][1] = item
            with self.assertRaises(ValueError):
                sample(views)

    def test_oracle_cannot_use_two_boxes_and_cannot_change_frozen_picks(self):
        views = crops()
        views[0][0] = (.99, A)
        views[1][0] = (.6, B)
        views[3][0] = (.7, D)
        row = sample(views)

        def exact_match(boxes, selected):
            return [b for b in boxes if any(s['box'] == b for s in selected)]

        def report(scope):
            return budget.score({'x': row}, {'x': dict(boxes=[B, D])}, {}, scope, exact_match, None)['multi']

        self.assertEqual(report('alarm')['highest']['extra'], 0)
        every = report('every')
        self.assertEqual(every['highest']['hits'], 0)
        self.assertEqual(every['oracle_raw']['hits'], 1)
        self.assertEqual(every['oracle_raw']['complete'], 0)
        self.assertEqual(row['picks']['highest']['box'], A)
        row['picks'].pop('highest')
        with self.assertRaises(ValueError):
            report('every')
