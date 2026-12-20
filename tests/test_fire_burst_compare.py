"""Small, deterministic controls for the offline comparison."""

from importlib.util import find_spec
import unittest

READY = all(find_spec(k) for k in ("cv2", "numpy"))
if READY:
    from scripts.fire_burst_compare import decide, source, outcome_pin

LEFT = [0.1, 0.1, 0.25, 0.25]
RIGHT = [0.7, 0.65, 0.8, 0.75]


def shot(n, when, *, box=LEFT, expert=LEFT, stable=True, repeat=False, original=False):
    return dict(
        frame=n,
        media=when,
        scene=0 if repeat else n,
        repeat=repeat,
        stable=stable,
        primary=0.9 if original else 0.27,
        secondary=0.1,
        alarm=original,
        expert=expert,
        pbox=box,
        sbox=None,
        base=box if original else None,
    )


@unittest.skipUnless(READY, "Uses the offline smoke analysis environment")
class BurstTests(unittest.TestCase):
    def test_reproduction_ignores_inference_runtime_only(self):
        data = [dict(shot(i, i), ms=200) for i in range(2)]
        pin = outcome_pin({"one": data})
        self.assertEqual(outcome_pin({"one": [dict(row, ms=400) for row in data]}), pin)
        for alternative in (
            list(reversed(data)),
            [data[0], dict(data[1], primary=0.3)],
            [data[0], dict(data[1], media=5)],
            [data[0], dict(data[1], stable=False)],
        ):
            self.assertNotEqual(outcome_pin({"one": alternative}), pin)

    def test_primary_never_delayed_and_not_recycled_as_corroboration(self):
        entries = [shot(0, 0, original=True, stable=False, expert=None), shot(1, 2)]
        one, two = decide(entries, timed=True)
        self.assertTrue(all(value == LEFT for value in one.values()))
        self.assertEqual(two["same_area"], LEFT)
        self.assertFalse(two["recent"] or two["sustained"])

    def test_empty_transition_short_circuits_history(self):
        for middle in (
            shot(1, 0.5, stable=False, expert=None),
            shot(1, 0.5, box=RIGHT),
        ):
            outputs = list(decide([shot(0, 0), middle, shot(2, 2)], timed=True, gap=1))
            self.assertFalse(outputs[-1]["recent"] or outputs[-1]["sustained"])
        outputs = list(
            decide(
                [shot(0, 0), shot(1, 0.5, stable=False, expert=None), shot(2, 2)],
                timed=True,
            )
        )
        self.assertFalse(outputs[-1]["recent"] or outputs[-1]["sustained"])

    def test_distinct_candidates_only_no_duplicate_refresh(self):
        outputs = list(
            decide([shot(0, 0), shot(1, 2, repeat=True), shot(2, 31)], timed=True)
        )
        self.assertFalse(outputs[1]["recent"] or outputs[1]["sustained"])
        self.assertFalse(outputs[2]["sustained"])
        self.assertEqual(outputs[2]["recent"], LEFT)
        outputs = list(
            decide([shot(0, 0), shot(1, 2, box=RIGHT, expert=RIGHT)], timed=True)
        )
        self.assertFalse(outputs[-1]["recent"] or outputs[-1]["sustained"])

    def test_window_and_actual_clocks(self):
        series = [shot(0, 0), shot(1, 0.25), shot(2, 1, expert=None), shot(3, 30)]
        responses = list(decide(series, timed=True))
        self.assertTrue(responses[1]["recent"])
        self.assertFalse(responses[1]["sustained"])
        self.assertEqual(responses[-1]["sustained"], LEFT)
        for row in series:
            del row["media"]
        order = list(decide(series, timed=False))
        self.assertNotIn("sustained", order[-1])
        self.assertTrue(order[-1]["recent"])

    def test_no_credit_without_confirming_box(self):
        record = dict(
            primary=0.21,
            secondary=0.1,
            alarm=False,
            box=LEFT,
            secondary_box=None,
            ms=100,
        )
        for top in (
            None,
            [0.49, LEFT],
            [0.99, RIGHT],
            [0.95, [0.01, 0.02, 0.99, 0.98]],
        ):
            candidate = source(dict(record, expert=top))
            row = dict(candidate, frame=1, media=0, scene=1, repeat=False)
            self.assertFalse(next(decide([row], timed=True))["same_area"])

    def test_reject_broken_series(self):
        for second in (
            shot(0, 1, repeat=True),
            shot(1, 0),
            shot(1, 1, repeat=False) | {"scene": 0},
        ):
            with self.assertRaises(ValueError):
                list(decide([shot(0, 0), second], timed=True))
