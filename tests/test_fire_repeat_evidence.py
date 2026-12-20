"""Check the ordering, exposure and evidence limits of the offline comparison."""
from fractions import Fraction
from importlib.util import find_spec
from unittest import TestCase, skipUnless

from scripts.fire_repeat_evidence import changing, compare, contrast


def sample(t, x=.30, **values):
    box = [x, .30, x+.2, .5]
    row = dict(pts=t, primary=.06, secondary=.65, box=box, secondary_box=box)
    row.update(values)
    return row


def evaluate(*rows, rejected=(), levels=(20, 12)):
    def match(j, i):
        return ((j, i) not in rejected, levels)
    return compare(rows, list(range(len(rows))), Fraction(1, 10), match)


class Evidence(TestCase):
    def test_stop_at_primary_even_if_auxiliary_pair_would_form(self):
        result = evaluate(sample(0), sample(5), sample(20, .32, primary=.5), sample(25, .32))
        self.assertEqual(result, dict(main=2, before_main={}))
        result = evaluate(sample(0), sample(5), sample(20, .32), sample(21, primary=.5))
        self.assertEqual(result["main"], 3)
        self.assertEqual(result["before_main"]["repeat"]["frames"], [0, 2])
        self.assertEqual(result["before_main"]["triple_motion"]["frames"], [0, 1, 2])

    def test_fixed_box_triple_needs_three_different_registered_photos(self):
        rows = [sample(0), sample(5), sample(20)]
        result = evaluate(*rows, levels=(15, 10))["before_main"]
        self.assertEqual(set(result), {"triple"})
        for edge in ((0, 1), (0, 2), (1, 2)):
            self.assertEqual(evaluate(*rows, rejected={edge}, levels=None)["before_main"], {})
        for middle in (sample(4), sample(5, box=None), sample(5, .54), sample(5, secondary=.49)):
            self.assertNotIn("triple", evaluate(rows[0], middle, rows[-1])["before_main"])

    def test_time_and_proposal_boundaries(self):
        for current in (sample(19, .32), sample(61, .32), sample(21, .55),
                        sample(20, secondary_box=None), sample(60, .32, secondary=.49),
                        sample(21, secondary_box=[.1, .1, .9, .9])):
            self.assertFalse(evaluate(sample(0), current)["before_main"])
        self.assertIn("repeat", evaluate(sample(0), sample(60, .32))["before_main"])

    @skipUnless(find_spec("numpy"), "Requires the image processing environment")
    def test_global_brightness_and_motion_outside_box_do_not_confirm_smoke(self):
        import numpy as np
        left = np.full((100, 100), 40, np.uint8)
        right = left + 30
        region = [.3, .3, .5, .5]
        self.assertEqual(contrast(left, right, region), [0, 0])
        right[30:50, 30:50] -= 20
        self.assertTrue(changing(contrast(left, right, region)))
        right[20:29, 20:60] -= 20
        self.assertFalse(changing(contrast(left, right, region)))
        self.assertIsNone(contrast(left, right, [.1, .1, .13, .13]))
        self.assertTrue(changing([10, 4]))
        self.assertFalse(changing([9, 0]))
