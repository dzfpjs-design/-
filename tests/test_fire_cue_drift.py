"""Purely synthetic scenes; no video, storage, credentials or service."""

from copy import deepcopy
import json
import unittest

from scripts.fire_cue_drift import analyze

A = [0.1, 0.1, 0.4, 0.4]
B = [0.2, 0.1, 0.5, 0.4]
C = [0.3, 0.1, 0.6, 0.4]
FAR = [0.6, 0.6, 0.9, 0.9]


def row(t, box=A, refs=(), **flags):
    base = dict(
        stamp=1000 + t,
        group="cam",
        alarm=False,
        follow=False,
        current=None,
        method=dict(ready=flags.pop("ready", True), extra=box),
    )
    if refs:
        base["boxes"] = list(refs)
    if "event" in flags:
        base["lag"] = t
    return {**base, **flags}


class CueDrift(unittest.TestCase):
    def test_drift_crosses_box_boundary_but_not_neighbor_boundary(self):
        data = [
            row(-60, A, event="one"),
            row(0, B, [C], event="one"),
            row(60, C, [C], event="one"),
            row(120, C, [C], event="one"),
        ]
        saved = deepcopy(data)
        counts = analyze(reversed(data), "method")
        self.assertEqual(data, saved)
        self.assertEqual(counts, analyze(data, "method"))
        self.assertEqual(json.loads(json.dumps(counts)), counts)
        self.assertEqual(
            (counts["drift"], counts["recent_splits"], counts["events_60"]), (1, 0, 1)
        )
        time, previous, anchor = (
            counts["strategies"][k] for k in ("time", "previous", "anchor")
        )
        self.assertEqual(time, previous)
        self.assertEqual(previous["lost_events_60"], ["one"])
        self.assertEqual(
            (anchor["groups"], anchor["merged"], anchor["events_60"]), (2, 2, 1)
        )
        self.assertEqual(anchor["lost_events_60"], [])
        self.assertEqual(anchor["stale"], 1)
        self.assertEqual(
            [(x["lag"], x["head"], x["stale"]) for x in anchor["lost_frames"]],
            [(0, 940, True), (120, 1060, False)],
        )
        for s in (time, previous, anchor):
            self.assertEqual(s["located"] + len(s["lost_frames"]), counts["located"])

    def test_first_and_last_are_not_a_substitute_for_inner_hits(self):
        rows = [row(-30), row(0, A, [A]), row(30, A, [A]), row(60), row(530, A, [A])]
        for policy in analyze(rows, "method")["strategies"].values():
            self.assertEqual(
                (policy["endpoints"], policy["endpoint_hits"], policy["middle_hits"]),
                (3, 1, 2),
            )

    def test_same_event_in_another_view_preserves_event_hit(self):
        data = [
            row(-2, event="one"),
            row(60, A, [A], event="one"),
            row(60, C, [C], group="backup", event="one"),
            row(60, A, [A], event="two"),
            row(61, A, [A], event="late"),
        ]
        counts = analyze(data, "method")
        self.assertEqual((counts["located"], counts["events_60"]), (4, 2))
        self.assertEqual(counts["strategies"]["time"]["lost_events_60"], [])
        self.assertEqual(counts["strategies"]["time"]["groups"], 4)
        self.assertEqual(len(counts["strategies"]["time"]["lost_frames"]), 1)

    def test_alarm_existing_position_unavailable_and_gap_break_all_chains(self):
        for condition in (
            dict(alarm=True),
            dict(follow=True),
            dict(current=A),
            dict(ready=False),
            dict(good=False),
            dict(state="alignment"),
        ):
            with self.subTest(condition=condition):
                counts = analyze([row(0), row(1, None, **condition), row(2)], "method")
                self.assertEqual(counts["extras"], 2)
                self.assertTrue(
                    all(v["groups"] == 2 for v in counts["strategies"].values())
                )
        for seq, expected in [
            ([row(0), row(151)], 2),
            ([row(0), row(150, None), row(300)], 1),
            ([row(0), row(125, None), row(250, None), row(301)], 2),
        ]:
            counts = analyze(seq, "method")
            self.assertTrue(
                all(v["groups"] == expected for v in counts["strategies"].values())
            )

    def test_split_geometry_and_multiple_references(self):
        data = [row(0, A), row(30, C, [A, C]), row(60, FAR), row(90, None, [A])]
        counts = analyze(data, "method")
        self.assertEqual((counts["recent_splits"], counts["nearby_splits"]), (2, 1))
        self.assertEqual((counts["annotated"], counts["annotated_extras"]), (2, 1))
        self.assertEqual(counts["strategies"]["time"]["stale"], 1)
        self.assertEqual(counts["strategies"]["previous"]["groups"], 3)
        self.assertEqual(counts["events_60"], 0)

    def test_non_unique_clock_and_malformed_position(self):
        with self.assertRaises(ValueError):
            analyze([row(0), row(0, None, alarm=True)], "method")
        with self.assertRaises(ValueError):
            analyze([row(0, [0, 0, 0, 1])], "method")
        self.assertEqual(analyze([], "method")["strategies"]["anchor"]["groups"], 0)
