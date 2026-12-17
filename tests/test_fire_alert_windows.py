import unittest

from scripts.fire_alert_windows import overlap


class Windows(unittest.TestCase):
    def test_phase_wrap_end_exclusion_and_single_credit_per_clip(self):
        # A 0s alarm is included by a window starting at 3s of the previous
        # cycle. The window starting at 2.5s ends just before that alarm.
        self.assertEqual(overlap([[0, 5, 10], []], 5), [1,0,0,0,0,0,1,1,1,1])
        self.assertEqual(overlap([[0], [2.5]], 5), [1]*10)
        self.assertEqual(overlap([[2.499], [2.5], [2.501]], 30)[0], 1)

    def test_invalid_clock_and_period(self):
        for period in (0,2,3.5):
            with self.assertRaises(ValueError):
                overlap([[]], period)
        with self.assertRaises(ValueError):
            overlap([[-0.1]], 30)
