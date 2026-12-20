"""Guard development clocks, camera boundaries and supplemental decisions."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from scripts import fire_projectx_clock as clock
from scripts import fire_opening_view as view, fire_opening_score as score
from scripts.fire_blind_infer import freeze

STAMP = " X:+130.30 Y:-4.11 Z:1.0 PTZ: 2016:08:06 15:04:04.45"
BOX = [0.15, 0.23, 0.42, 0.54]


def item(t, pixel="x", pose="A"):
    return [
        1,
        [f"2016-06-03T16:11:{t:02d}.000", pose] if t is not None else None,
        pixel,
    ]


def decision(p, aux, response=False):
    entry = dict(
        box=BOX if response else None, response=response, alarm=response, secondary=aux
    )
    return dict(
        temporal=entry,
        smokeynet=None,
        yolo11n=dict(score=p, response=response, box=entry["box"]),
    )


class CameraClock(TestCase):
    def test_clock_with_signed_pose_and_hundredths(self):
        stamp, pose = clock.parse(STAMP)
        self.assertEqual(pose, "+130.30/-4.11/1.0")
        self.assertEqual(
            clock.ticks(stamp) - clock.ticks("2016-08-06T15:04:02.830"), 162
        )
        self.assertEqual(
            clock.ticks("2016-06-04T00:00:00.130")
            - clock.ticks("2016-06-03T23:59:59.990"),
            14,
        )

    def test_incomplete_or_impossible_glyphs_cannot_be_filled(self):
        for before, after in (
            ("04.45", "04.?5"),
            ("08:06", "02:30"),
            ("Y:-", "Y: "),
            ("15:04", "25:04"),
            ("Z:1.0", "Z:0.0"),
        ):
            self.assertIsNone(clock.parse(STAMP.replace(before, after)))
        self.assertIsNone(clock.parse(STAMP + STAMP))

    def test_turn_away_and_return_never_bridge(self):
        data = [
            item(0, "a"),
            item(1, "b"),
            item(2, "c", "B"),
            item(3, "d"),
            item(5, "e"),
        ]
        self.assertEqual(list(clock.segments(data)), [[0, 1], [2], [3, 4]])

    def test_repeated_exposures_stale_capture_missing_clock_and_gap(self):
        data = [
            item(0, "a"),
            item(0, "b"),
            item(4, "a"),
            item(6, "c"),
            item(5, "d"),
            item(7, "e"),
            item(None),
            item(18, "f"),
            item(30, "g"),
        ]
        self.assertEqual(list(clock.segments(data)), [[0, 3], [5], [7], [8]])

    def test_repeated_frame_does_not_extend_a_live_window(self):
        self.assertEqual(
            list(clock.segments([item(1), item(9), item(12, "b")])), [[0], [2]]
        )

    def test_cache_damage_is_detected(self):
        with TemporaryDirectory() as d:
            p = Path(d) / "input"
            key = freeze(p, {"observed": 3})
            self.assertEqual(clock.read(p, key), {"observed": 3})
            p.write_bytes(b'{"observed":2}')
            with self.assertRaises(ValueError):
                clock.read(p, key)


class FollowUp(TestCase):
    def test_never_overwrite_or_raise_an_alarm(self):
        other = [0.6, 0.6, 0.7, 0.7]
        row = decision(0.85, 0.9, True)
        out = score.decisions(row, dict(top=[0.99, other], scores={}))
        for arm in ("assisted", "plus-full", "both-scales"):
            self.assertIs(out[arm], row["temporal"])
            self.assertEqual(out[arm]["box"], BOX)
        self.assertIsNone(out["smokeynet"])

    def test_score_floors_and_no_scoring_with_labels(self):
        for p, s, expert, want in (
            (0.199, 0.49, 0.99, False),
            (0.2, 0, 0.5, True),
            (0.1, 0.50, 0.8, True),
            (0.3, 0.7, 0.49, False),
        ):
            output = score.decisions(decision(p, s), dict(top=[expert, BOX], scores={}))
            self.assertEqual(output["assisted"]["response"], want)
            self.assertFalse(output["assisted"]["alarm"])
            self.assertEqual(output["plus-full"]["response"], expert >= 0.5)

    def test_earlier_response_must_still_be_scored_at_the_right_place(self):
        def frame(t, box):
            return dict(
                decisions={"temporal": dict(box=box, response=box is not None)},
                offset=t,
                marks=[BOX] if t >= 0 else [],
            )

        points = [frame(-8, BOX), frame(0, [0.0, 0.0, 0.09, 0.11]), frame(52, BOX)]
        row = score.evaluate(points, "temporal")
        self.assertEqual((row["response"], row["precise"], row["matched"]), (0, 52, 1))
        self.assertFalse(row["within_from_previous"])
        self.assertFalse(row["no_prior"])
        self.assertEqual(row["pre_count"], 1)

    def test_exactly_60_seconds_is_not_strictly_earlier(self):
        arms = {a: dict(response=True) for a in score.ARMS}
        self.assertEqual(score.elapsed([(6009, arms)], 10)["yolo11n"], 5999)
        with self.assertRaises(ValueError):
            score.elapsed([(6010, arms)], 10)
        with self.assertRaises(ValueError):
            score.elapsed([(9, arms)], 10)

    def test_zero_is_a_result(self):
        self.assertEqual(view.category(11, 0), "early")
        self.assertEqual(view.category(None, 0), "gain")
        self.assertEqual(view.category(0, 0), "same")
        self.assertEqual(view.category(None, None), "miss")


class Dates(TestCase):
    def test_same_date_another_camera_or_reencoded_image_stays_exposed(self):
        from scripts.fire_opening_overlap import overlap

        def row(key, day, cam, stamp, h):
            return dict(
                key=key,
                day=day,
                camera=cam,
                excluded=None,
                frames=[dict(stamp=stamp, sha256=h)],
            )

        groups = [
            row("a", "one", "south", 2, "changed"),
            row("b", "one", "east", 3, "other"),
            row("c", "two", "west", 4, "seen"),
            row("d", "three", "new", 5, "fresh"),
        ]
        prior = [(("south", "one", 2), "seen")]
        totals, eligible = overlap(groups, prior)
        self.assertEqual(eligible, {"d"})
        self.assertEqual(totals["exact"], 1)
        self.assertEqual(totals["same_capture"], 1)
        self.assertEqual(totals["prior_views"], 3)
