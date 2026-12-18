"""Development folds and station-day statistics need no live services or weights."""
from importlib.util import find_spec
from unittest import TestCase, skipUnless

VISION = all(find_spec(name) for name in ('numpy', 'cv2'))
if VISION:
    from scripts import fire_season_folds as season


@skipUnless(VISION, 'Offline vision dependencies required')
class SeasonFolds(TestCase):
    @staticmethod
    def row(key, day='20240101', site='hp', stamp=0, score=None, control=True):
        return dict(digest=key, key=key, group=f'{day}_FIRE_{site}-n-mobo-c',
                    site=site, stamp=stamp, score=score, control=control)

    def test_purges_all_matching_dates_and_raw_exposures(self):
        held = [self.row('h1'), self.row('h2', '20240102')]
        other = [self.row('a', site='rm'), self.row('b', '20240102', 'pi')]
        wanted = self.row('c', '20240103', 'smer')
        train, test = season.split(held + other + [wanted], 'hp')
        self.assertEqual((train, test), ([wanted], held))
        with self.assertRaises(ValueError):
            season.split(held + other + [dict(wanted, digest='h1')], 'hp')
        with self.assertRaises(ValueError):
            season.split(held + [dict(wanted, group='20240103_FIRE_hp-s-mobo-c')], 'hp')
        self.assertEqual(season.camera(dict(wanted, group='20240103_FIRE-smer-tcs8-mobo-c')),
                         'smer-tcs8-mobo-c')

    def test_five_minute_peak_is_shared_across_views_but_not_days(self):
        a = self.row('a', stamp=0, score=season.LIMIT)
        b = dict(self.row('b', stamp=299, score=-2), group='20240101_FIRE_hp-s-mobo-c')
        c = self.row('c', stamp=300, score=-3)
        d = self.row('d', day='20240102', score=1)
        blocks, daily, values = season.block_summary([c, d, b, a])
        self.assertEqual([entry['key'] for entry in blocks], ['a', 'c', 'd'])
        self.assertEqual([entry['rate'] for entry in daily], [.5, 1])
        self.assertEqual(values['exceeded'], 2)
        self.assertEqual(values['day_mean_rate'], .75)
        self.assertNotEqual(values['day_mean_rate'], 2/3)

    def test_missing_background_does_not_mean_a_clear_camera(self):
        rows = [self.row('a'), self.row('b', day='20240102', score=1, control=False),
                self.row('c', day='20240103', score=2)]
        blocks, daily, total = season.block_summary(rows)
        self.assertEqual((len(blocks), len(daily), total['scored_days']), (2, 3, 1))
        self.assertIsNone(blocks[0]['score'])
        self.assertIsNone(daily[1]['rate'])
        self.assertEqual(total['day_mean_rate'], 1)
        self.assertIsNone(season.block_summary(rows[:2])[2]['day_mean_rate'])

    def test_first_minute_excludes_unboxed_and_retains_missed_history(self):
        positive = dict(self.row('first', score=0, control=False), t=60, box=[0, 0, .1, .1],
                        iou=.5, learnable=True)
        before = dict(positive, t=-30, box=None, iou=0, learnable=False)
        second = dict(positive, group='second', t=59, score=None, iou=0, learnable=False)
        absent = dict(before, group='unknown', t=10)
        got = season.measure([positive, before, second, absent])
        self.assertEqual((got['early_groups'], got['early_hits'], got['early_strict']), (2, 1, 0))
        self.assertEqual((got['early_unboxed'], got['early_without_history']), (1, 1))
        self.assertEqual(got['early_no_prior'], 0)
