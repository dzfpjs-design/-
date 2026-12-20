"""Exercise replay against real image decoding, landmark alignment and smoke triage."""

from functools import lru_cache
from hashlib import sha256
from importlib.util import find_spec
import unittest

if find_spec("PIL") is None:
    raise unittest.SkipTest("requires the smoke image environment")

try:
    import cv2
    import numpy as np
    from scripts import fire_stream_policy as policy
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL"):
        raise
    raise unittest.SkipTest("requires the smoke image environment") from exc


A = (.125, .125, .375, .375)
B = (.1875, .125, .4375, .375)
C = (.625, .625, .875, .875)
JOINT = policy.ARMS.index("joint")
HISTORY = policy.ARMS.index("history")


@lru_cache(maxsize=12)
def photo(change, seed=7):
    shape = (360, 640, 3)
    if seed is None:
        pixels = np.full(shape, 96, np.uint8)
    else:
        pixels = np.random.default_rng(seed).integers(0, 256, shape, dtype=np.uint8)
        pixels[140:160, 220:240] = change
    ok, encoded = cv2.imencode(".png", pixels)
    assert ok
    return encoded.tobytes()


def proposals(box):
    return {"prior": None, "contrast_extra": None,
            "contrast": None if box is None else dict(score=1.2, before=box, prompt=True)}


def point(t, change, head=None, *, seed=7, source="north", primary=.01, box=A):
    raw = photo(change, seed)
    pair = dict(primary=primary, box=box, secondary=.01, secondary_box=None)
    return policy.picture(source, t, sha256(raw).hexdigest(), pair, raw, proposals(head))


class ObservationClock(unittest.TestCase):
    def test_phase_and_gap_skip_expired_ticks_without_drift(self):
        clock = policy.Sampling("10s", 3)
        seen = []
        for t in (100, 102.99, 103, 112, 114, 148, 149, 152.99, 153):
            if clock.observe(t):
                seen.append(t)
                clock.complete(True)
        self.assertEqual(seen, [103, 114, 148, 153])

    def test_burst_is_bounded_and_only_regular_samples_can_extend_it(self):
        clock = policy.Sampling("60s+", 0)
        seen = []
        for t in (0, .99, 1, 1.1, 9, 10, 11, 19, 59, 60, 61):
            if clock.observe(t):
                seen.append((t, clock.regular))
                clock.complete(t < 60)
        self.assertEqual(seen, [(0, True), (1, False), (9, False), (10, False), (60, True)])

    def test_invalid_state_and_clock_inputs_can_be_retried(self):
        for setting, phase in (("full", 1), ("1s", True), ("10s+", -1), ("60s", 60)):
            with self.assertRaises(ValueError):
                policy.Sampling(setting, phase)
        clock = policy.Sampling("10s+", 0)
        with self.assertRaises(ValueError):
            clock.complete(False)
        self.assertTrue(clock.observe(2))
        with self.assertRaises(ValueError):
            clock.observe(3)
        with self.assertRaises(ValueError):
            clock.complete(1)
        clock.complete(True)
        for t in (2, 1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                clock.observe(t)
        self.assertTrue(clock.observe(3))
        clock.complete(False)

    def test_unsampled_hint_cannot_accelerate_the_clock(self):
        frames = [point(0, 1), point(1, 2, A), point(2, 3), point(10, 4, B), point(11, 5)]
        stream = policy.Timeline(frames)
        seen, boosts = stream.run("10s+", 0)
        self.assertEqual([i for i, _, _ in seen], [0, 3, 4])
        self.assertEqual(boosts, 1)
        self.assertIsNone(seen[1][2][HISTORY])


class Evidence(unittest.TestCase):
    def test_primary_alarm_preserved_even_on_flat_image_with_competing_head(self):
        stream = policy.Timeline([point(0, 1, C, seed=None, primary=.5)])
        alarm, boxes, accelerate = stream.verdict(0, ())
        self.assertTrue(alarm)
        self.assertEqual(boxes, (A,) * len(policy.ARMS))
        self.assertFalse(accelerate)
        below = policy.Timeline([point(0, 1, primary=.49999)])
        self.assertFalse(below.verdict(0, ())[0])

    def test_weak_thresholds_and_broad_or_unrelated_box(self):
        self.assertEqual(policy.weak_boxes(.2, A, .5, C), [A, C])
        self.assertEqual(policy.weak_boxes(.19999, A, .49999, C), [])
        self.assertEqual(policy.weak_boxes(.4, (0., 0., .5, .3), .5, None), [])
        for hint, expected in [(B, B), (C, None)]:
            result = policy.Timeline([point(0, 0, hint, primary=.2)]).verdict(0, ())
            self.assertEqual(result[1][JOINT], expected)
            self.assertTrue(result[2])

    def test_low_detail_cannot_corroborate_or_start_a_burst(self):
        current = point(0, 2, B, seed=None, primary=.3)
        self.assertFalse(current.good)
        alarm, boxes, weak = policy.Timeline([current]).verdict(0, ())
        self.assertFalse(alarm or weak)
        self.assertIsNone(boxes[JOINT])
        self.assertIsNone(boxes[HISTORY])

    def test_registered_previous_frame_only_in_inclusive_window(self):
        for delta, expected in [(1.99, None), (2, B), (30, B), (30.01, None)]:
            with self.subTest(delta=delta):
                stream = policy.Timeline([point(0, 1, A), point(delta, 2, B)])
                _, boxes, _ = stream.verdict(1, (0,))
                self.assertIsNone(boxes[JOINT])
                self.assertEqual(boxes[HISTORY], expected)

    def test_repeated_scene_static_box_and_view_change_are_not_support(self):
        first = point(0, 1, A)
        for second in (point(5, 1, B), point(5, 2, A), point(5, 2, C), point(5, 2, B, seed=19)):
            stream = policy.Timeline([first, second])
            self.assertIsNone(stream.verdict(1, (0,))[1][HISTORY])

    def test_cache_does_not_leak_between_future_and_sampled_histories(self):
        frames = [point(0, 1), point(5, 2, A), point(10, 3, B)]
        stream = policy.Timeline(frames)
        full, _ = stream.run("full", 0)
        self.assertIsNone(full[1][2][HISTORY])
        self.assertEqual(full[2][2][HISTORY], B)
        sparse, _ = stream.run("10s", 0)
        self.assertEqual([i for i, _, _ in sparse], [0, 2])
        self.assertIsNone(sparse[1][2][HISTORY])
        self.assertEqual(stream.run("full", 0)[0], full)

    def test_evicted_first_frame_is_not_reused(self):
        first, last = point(0, 1, A), point(10, 3, B)
        fillers = [point(i / 4, 20 + i) for i in range(1, 33)]
        stream = policy.Timeline([first, *fillers, last])
        self.assertEqual(stream.verdict(33, (0,))[1][HISTORY], B)
        self.assertIsNone(stream.run("full", 0)[0][-1][2][HISTORY])
        with self.assertRaises(ValueError):
            stream.verdict(33, tuple(range(33)))

    def test_bad_order_mixed_source_and_invalid_history(self):
        a, b = point(0, 1), point(1, 2)
        for frames in ([], [b, a], [a, a], [a, point(1, 2, source="south")]):
            with self.assertRaises(ValueError):
                policy.Timeline(frames)
        stream = policy.Timeline([a, b, point(2, 3)])
        for history in ((-1,), (0, 0), (1, 0), (2,), (3,)):
            with self.assertRaises(ValueError):
                stream.verdict(2, history)

    def test_illegal_indices_cannot_alias_cached_integer_keys(self):
        stream = policy.Timeline([point(0, 1), point(1, 2)])
        expected = stream.verdict(1, (0,))
        for index in (-1, 2, True, 1.0):
            with self.assertRaises(ValueError):
                stream.verdict(index, (0,))
        for history in ((False,), (0.0,), [0], None):
            with self.assertRaises(ValueError):
                stream.verdict(1, history)
        self.assertEqual(stream.verdict(1, (0,)), expected)

    def test_invalid_observation_and_prompt_do_not_substitute_an_empty_result(self):
        pair = dict(primary=.1, box=A, secondary=.1, secondary_box=None)
        with self.assertRaises(ValueError):
            policy.picture("east", 0, sha256(b"").hexdigest(), pair, b"", proposals(A))
        for changes in (dict(score=float("nan")), dict(prompt=1), dict(before=(0, 0, 0, 0))):
            bad = proposals(A)
            bad["contrast"].update(changes)
            with self.assertRaises(ValueError):
                policy.prompts(bad)
        with self.assertRaises(ValueError):
            policy.prompts({"prior": None})
        self.assertEqual(policy.prompts(proposals(A)), (None, A, None))
