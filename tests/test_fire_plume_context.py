"""Causal smoke-candidate features, independent of model training or image archives."""

from copy import deepcopy
import unittest

try:
    import numpy as np
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    raise unittest.SkipTest("requires the local camera model runtime") from exc

from scripts.fire_plume_context import SceneHistory, SPATIAL


T = 1_700_000_000
LEFT = (0.1, 0.1, 0.3, 0.3)
NEAR = (0.12, 0.12, 0.32, 0.32)
FAR = (0.6, 0.6, 0.8, 0.8)


def pick(original=LEFT, box=None, **kwargs):
    item = dict(
        original=list(original),
        box=list(original if box is None else box),
        source=0.35,
        score=0.7,
        valid=True,
    )
    item.update(kwargs)
    return item


def after(earlier, current, dt=60):
    scene = SceneHistory()
    scene.step("A", T, earlier)
    return scene.step("A", T + dt, current)


class PlumeContext(unittest.TestCase):
    def test_empty_and_maximum_size_and_finite_probability_endpoints(self):
        scene = SceneHistory()
        empty = scene.step("A", T, [])
        rows = [
            pick(
                (0.0, 0.0, 1.0, 1.0),
                (0.0, 0.0, 1e-9, 1e-9),
                source=float(i % 2),
                score=float(1 - i % 2),
                valid=i % 2 == 0,
            )
            for i in range(20)
        ]
        with np.errstate(all="raise"):
            first = scene.step("A", T + 1, rows)
            second = scene.step("A", T + 2, rows)
        self.assertIsInstance(first, np.ndarray)
        self.assertGreater(first.shape[1], SPATIAL)
        self.assertEqual(empty.shape, (0, first.shape[1]))
        for matrix in (first, second):
            self.assertEqual(matrix.shape, (40, first.shape[1]))
            self.assertTrue(np.isfinite(matrix).all())
        np.testing.assert_array_equal(first[:, SPATIAL:], 0.0)

    def test_gap_empty_and_group_change_remove_all_previous_evidence(self):
        rows = [pick()]
        fresh = SceneHistory().step("A", T, rows)
        self.assertTrue(after(rows, rows, 150)[:, SPATIAL:].any())
        np.testing.assert_array_equal(after(rows, rows, 151), fresh)
        scene = SceneHistory()
        scene.step("A", T, rows)
        scene.step("A", T + 1, [])
        with self.assertRaises(ValueError):
            scene.step("A", T + 1, rows)
        np.testing.assert_array_equal(scene.step("A", T + 2, rows), fresh)
        np.testing.assert_array_equal(scene.step("B", T - 1, rows), fresh)
        np.testing.assert_array_equal(scene.step("A", T + 3, rows), fresh)

    def test_only_eight_prior_exposures_within_420_seconds(self):
        def frame(times, include_first):
            scene = SceneHistory()
            if include_first:
                scene.step("A", T, [pick()])
            for dt in times[:-1]:
                scene.step("A", T + dt, [pick(FAR)])
            return scene.step("A", T + times[-1], [pick()])

        boundary = (140, 280, 420)
        self.assertFalse(np.array_equal(frame(boundary, True), frame(boundary, False)))
        for times in ((140, 280, 421), range(1, 10)):
            np.testing.assert_array_equal(frame(times, True), frame(times, False))

    def test_location_matches_the_correct_alternative_without_changing_spatial_features(
        self,
    ):
        rows = [pick(NEAR, FAR), pick(FAR, NEAR)]
        fresh = SceneHistory().step("A", T, rows)
        result = after([pick()], rows)
        np.testing.assert_array_equal(result[:, :SPATIAL], fresh[:, :SPATIAL])
        context = result[:, SPATIAL:]
        np.testing.assert_array_equal(context[0], context[3])
        np.testing.assert_array_equal(context[1], context[2])
        self.assertFalse(np.array_equal(context[0], context[1]))
        np.testing.assert_array_equal(
            context[0], after([pick()], [pick(NEAR)])[0, SPATIAL:]
        )
        np.testing.assert_array_equal(
            context[1], after([pick()], [pick(FAR)])[0, SPATIAL:]
        )

    def test_a_duplicate_in_one_exposure_is_not_another_time_observation(self):
        np.testing.assert_array_equal(
            after([pick()], [pick(NEAR)]), after([pick(), pick()], [pick(NEAR)])
        )

    def test_permuting_current_candidates_only_reorders_pairs_of_rows(self):
        rows = [
            pick(LEFT, NEAR),
            pick(FAR, score=0.9),
            pick(NEAR, source=0.1, valid=False),
        ]
        normal = after([pick()], rows)
        reordered = after([pick()], [rows[2], rows[0], rows[1]])
        np.testing.assert_array_equal(reordered, normal[[4, 5, 0, 1, 2, 3]])

    def test_tied_past_matches_have_no_input_order_preference(self):
        # Two corrected positions coincide, but their original areas differ.
        earlier = [pick(LEFT, NEAR), pick((0.1, 0.1, 0.2, 0.2), NEAR)]
        np.testing.assert_array_equal(
            after(earlier, [pick(NEAR)]), after(earlier[::-1], [pick(NEAR)])
        )

    def test_future_frames_and_caller_mutations_cannot_rewrite_the_past(self):
        scene = SceneHistory()
        rows = [pick(LEFT, NEAR)]
        original = deepcopy(rows)
        first = scene.step("A", T, rows)
        saved = first.copy()
        self.assertEqual(rows, original)
        rows[0]["original"][:] = FAR
        rows[0]["box"][:] = FAR
        rows[0]["score"] = 0.0
        current = [pick(NEAR)]
        actual = scene.step("A", T + 60, current)
        np.testing.assert_array_equal(actual, after(original, current))
        snapshot = actual.copy()
        for i in range(1, 11):
            scene.step("A", T + 60 + i, rows)
        scene.step("B", T, [])
        np.testing.assert_array_equal(first, saved)
        np.testing.assert_array_equal(actual, snapshot)

    def test_bad_group_clock_and_repeated_or_reversed_time_do_not_consume_a_frame(self):
        scene = SceneHistory()
        scene.step("A", T, [pick()])
        for group, stamp in (
            ("", T + 1),
            ("  ", T + 1),
            (None, T + 1),
            (1, T + 1),
            ("A", T),
            ("A", T - 1),
            ("B", True),
            ("B", None),
            ("B", float(T)),
            ("B", str(T)),
        ):
            with self.subTest(group=group, stamp=stamp), self.assertRaises(ValueError):
                scene.step(group, stamp, [])
        np.testing.assert_array_equal(
            scene.step("A", T + 60, [pick()]), after([pick()], [pick()])
        )

    def test_invalid_candidates_reject_the_whole_exposure_without_erasing_history(self):
        bad = [
            None,
            (),
            [None],
            [{}],
            [pick()] * 21,
            [pick(valid=1)],
            [pick(valid=None)],
        ]
        for key in pick():
            partial = pick()
            del partial[key]
            bad.append([partial])
        for key in ("source", "score"):
            for value in (True, None, "0.5", np.nan, np.inf, -1e-6, 1.000001):
                bad.append([pick(), pick(**{key: value})])
        for key in ("original", "box"):
            for box in (
                None,
                [0.0, 1.0],
                [0.0, 0.0, 0.0, 1.0],
                [0.0, 0.8, 0.5, 0.7],
                [-0.1, 0.0, 1.0, 1.0],
                [0.0, 0.0, 1.0, 1.1],
                [0.0, np.nan, 1.0, 1.0],
            ):
                bad.append([pick(), {**pick(), key: box}])
        scene = SceneHistory()
        scene.step("A", T, [pick()])
        for i, items in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(ValueError):
                scene.step("A", T + 60, items)
        np.testing.assert_array_equal(
            scene.step("A", T + 60, [pick()]), after([pick()], [pick()])
        )


if __name__ == "__main__":
    unittest.main()
