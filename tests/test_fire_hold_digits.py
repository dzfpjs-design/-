"""Synthetic camera displays only, no recordings or labels needed."""
from unittest import TestCase, skipUnless
from importlib.util import find_spec

from scripts.fire_projectx_hold_clock import Clock, parse


@skipUnless(find_spec("numpy"), "Run in the image-processing environment")
class PrintedDigits(TestCase):
    def test_moving_banner_ambiguous_clock_and_unreadable_character(self):
        import numpy as np

        rng = np.random.default_rng(123)
        glyphs = {k:rng.choice([0, 255], (16, 13)).astype("uint8") for k in "0123456789/:."}
        glyphs[" "] = np.zeros((16, 13), "uint8")

        def strip(line):
            return np.concatenate([glyphs[c] for c in line], axis=1)

        refs = ["2018/09/04 15:00:00.45", "2018/06/27 15:00:54.13"]
        clock = Clock(13, 16, [(strip(t), 0, t) for t in refs])
        third = "2019/11/22 12:34:56.78"
        crop = strip(third)
        image = np.pad(crop, ((0, 0), (37, 100)))
        self.assertEqual(clock.read(image), (parse(third), 37))
        self.assertIsNone(clock.read(np.concatenate([crop, crop], axis=1)))
        self.assertIsNone(clock.read(np.zeros_like(image)))
        self.assertIsNone(clock.read(strip("2019/11/31 12:34:56.78")))
        # A binary cutoff of 110 can see the seconds. A cutoff of 150 cannot.
        crop[:, 17*13:18*13] = np.minimum(crop[:, 17*13:18*13], 135)
        self.assertIsNone(clock.read(crop))

    def test_reference_with_two_conflicting_values_must_fail(self):
        import numpy as np

        sample = np.zeros((16, 13*22), "uint8")
        with self.assertRaisesRegex(ValueError, "does not verify"):
            Clock(13, 16, [(sample, 0, t) for t in ("2018/09/04 15:00:00.45", "2018/06/27 15:00:54.13")])
