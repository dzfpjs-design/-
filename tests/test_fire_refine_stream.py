"""Cross-camera checks for operator workload and cold-start recovery."""

import unittest

try:
    from scripts.fire_refine_burden import align, combined, summarize, verify_clock
    from scripts.fire_refine_stream import check_rows, spans
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "PIL", "cv2"}:
        raise
    raise unittest.SkipTest("requires the local camera model runtime") from exc


def sample(i, group="a"):
    return dict(
        digest=f"d{i}", watch=f"w{i}", group=group, stamp=i * 60, size=[640, 360]
    )


def inspect(row, original=0.9, **changes):
    center = [0.45, 0.45, 0.48, 0.48]
    right = [0.7, 0.6, 0.71, 0.62]
    baseline = dict(sha=row["watch"], good=True, cue=None, alarm=False, follow=False)
    baseline.update(changes)
    frame = dict(
        stamp=row["stamp"],
        watch=row["watch"],
        state="ok",
        prior=[row["stamp"] - n for n in (60, 120, 180)],
        scores=[
            dict(source=original, score=0.1, original=center, box=center),
            dict(source=0.01, score=0.9, original=right, box=right),
        ],
    )
    return row, frame, baseline, 0.5, 0.8


class Stream(unittest.TestCase):
    def test_cross_stream_overlap_source_clock_or_group_mismatch(self):
        row = sample(1)
        plan = [dict(key="d1", stamp=60, group="a")]
        check_rows([row], plan, set(), set())
        for patch, seen, watches in [
            ({}, {"d1"}, set()),
            ({}, set(), {"w1"}),
            ({"stamp": 61}, set(), set()),
            ({"group": "b"}, set(), set()),
            ({"digest": "d2"}, set(), set()),
        ]:
            with (
                self.subTest(patch=patch, seen=seen, watches=watches),
                self.assertRaises(ValueError),
            ):
                check_rows([{**row, **patch}], plan, seen, watches)
        with self.assertRaises(ValueError):
            check_rows([], plan, set(), set())

    def test_history_survives_batch_boundary_but_not_gap_or_resize(self):
        rows = [sample(i) for i in range(97)]
        frames = []
        for i in range(len(rows)):
            clocks = (
                []
                if i < 3
                else [60 * (i - 1), 60 * (i - 1 - min(i, 7) // 2), 60 * (i - min(i, 7))]
            )
            frames.append(dict(prior=clocks, state="ok" if clocks else "history"))
        rows.extend(sample(i) for i in range(100, 105))
        rows[-1]["size"] = [1280, 720]
        warm = dict(state="history", prior=[])
        frames.extend(
            [warm, warm, warm, dict(state="alignment", prior=[6120, 6060, 6000]), warm]
        )
        self.assertEqual(spans(rows)["gaps"], [97])
        verify_clock(rows, frames)
        for index, replacement in [
            (96, warm),
            (97, frames[96]),
            (-1, frames[-2]),
            (-2, dict(state="ok", prior=[6180, 6060, 6000])),
        ]:
            changed = frames.copy()
            changed[index] = replacement
            with self.subTest(index=index), self.assertRaises(ValueError):
                verify_clock(rows, changed)

    def test_unavailable_is_never_an_extra_or_a_negative_label(self):
        for state in ("alignment", "history"):
            args = inspect(sample(4))
            args[1].update(state=state, scores=[])
            if state == "history":
                args[1]["prior"] = []
            entry = summarize([align(*args)])
            self.assertEqual(entry["states"], {state: 1})
            for method in entry["methods"].values():
                self.assertEqual(method, dict(added=0, runs=0, unavailable=1))

    def test_reject_wrong_picture_future_or_inconsistent_state(self):
        for patch in (
            dict(watch="wrong"),
            dict(prior=[240, 120, 60]),
            dict(stamp=241),
            dict(prior=[180, 120]),
            dict(state="alignment"),
            dict(scores=[]),
        ):
            args = inspect(sample(4))
            args[1].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                align(*args)
        with self.assertRaises(ValueError):
            align(*inspect(sample(4), sha="wrong"))

    def test_no_extra_on_ineligible_frames_and_no_replacement(self):
        old = align(*inspect(sample(5)))
        new = align(*inspect(sample(6), 0.1))
        self.assertNotEqual(old["history"]["extra"], old["monitor_joint"]["extra"])
        self.assertEqual(old["history"], old["monitor_fill"])
        self.assertIsNone(new["history"]["extra"])
        self.assertEqual(new["monitor_fill"], new["monitor_joint"])
        busy = [
            align(*inspect(sample(i), **change))
            for i, change in enumerate(
                [
                    dict(good=False),
                    dict(alarm=True),
                    dict(follow=True),
                    dict(cue=[0.1, 0.1, 0.2, 0.2]),
                ],
                start=7,
            )
        ]
        counts = summarize([old, new, *busy])
        self.assertEqual(
            (counts["no_detail"], counts["alarms"], counts["existing_positions"]),
            (1, 1, 1),
        )
        self.assertEqual(counts["methods"]["history"]["added"], 1)
        self.assertEqual(counts["methods"]["monitor_fill"]["added"], 2)
        with self.assertRaises(ValueError):
            summarize([{**old, "monitor_fill": old["monitor_joint"]}])
        with self.assertRaises(ValueError):
            summarize([{**new, "follow": True}])

    def test_aggregate_rejects_reused_or_mixed_camera_keys(self):
        a, b, c = (
            align(*inspect(sample(i, group)))
            for i, group in [(4, "a"), (5, "a"), (4, "b")]
        )
        self.assertEqual(
            combined({"x": [a, b], "y": [c]})["methods"]["history"]["runs"], 2
        )
        for parts in ({"x": [a], "y": [b]}, {"x": [a, c]}, {"x": []}):
            with self.subTest(groups=list(parts)), self.assertRaises(ValueError):
                combined(parts)

    def test_prompt_runs_are_independent_across_cameras_and_after_five_minutes(self):
        rows = [
            align(*inspect(sample(i, group)))
            for i, group in [(9, "a"), (4, "a"), (4, "b"), (15, "a")]
        ]
        self.assertEqual(summarize(rows)["methods"]["monitor_fill"]["runs"], 3)
