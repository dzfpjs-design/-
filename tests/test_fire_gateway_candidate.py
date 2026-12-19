import unittest

from scripts.fire_gateway_candidate import compare


def frame(group, t, p=0, s=0, third=0):
    return dict(group=group, t=t, p=p, s=s, third=third)


class GatewayComparison(unittest.TestCase):
    def test_paired_windows_count_distinct_groups_and_daily_frames_separately(self):
        result = compare([
            frame('a', -1, s=.5), frame('b', -300, third=.5),
            frame('a', 0, p=.2), frame('a', 59, p=.8), frame('a', 60, third=.5),
            frame('b', 1, third=.5), frame('b', 60, s=.5),
            dict(day='first', p=.2, s=.5, third=.4),
            dict(day='first', p=.1, s=.49, third=.5),
            dict(day='first', p=.2, s=.8, third=.5),
        ])
        swapped = dict(total=2, baseline=1, third=1, added=1, lost_if_replaced=1)
        self.assertEqual(result['groups']['prior'], swapped)
        self.assertEqual(result['groups']['first'], swapped)
        self.assertEqual(result['groups']['inclusive'],
                         dict(total=2, baseline=2, third=2, added=0, lost_if_replaced=0))
        self.assertEqual(result['daily_frames']['first'],
                         dict(total=3, baseline=2, third=2, added=1, lost_if_replaced=1))

    def test_missing_frame_or_bad_score_cannot_be_counted_as_silence(self):
        for r in [frame('a', 60), frame('a', 1, s=None), frame('a', 0, third=float('nan')),
                  frame('a', 0, p=True), frame('a', 0, third=1.01)]:
            with self.assertRaises(ValueError):
                compare([frame('a', -1), r])
