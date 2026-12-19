"""Synthetic incidents and controls only."""

import json
import unittest

from scripts.fire_refine_metrics import evaluate

BOX = [0.10, 0.20, 0.20, 0.30]
OTHER = [0.50, 0.60, 0.70, 0.80]


def row(
    lag,
    *,
    event="incident",
    group="north",
    marked=True,
    current=None,
    extra=None,
    **overrides,
):
    return dict(
        event=event,
        lag=lag,
        group=group,
        stamp=10000 + lag,
        before=lag <= -300 and not marked,
        boxes=[BOX] if marked else [],
        alarm=False,
        follow=False,
        current=current,
        proposed=dict(ready=True, total=current or extra, extra=extra),
        **overrides,
    )


def run(rows=(), days=(), additional=()):
    records = dict(timeline=list(rows), days=list(days), additional=list(additional))
    return evaluate(records, ["proposed"])


def control(stamp, group="north", extra=BOX):
    return dict(
        stamp=stamp,
        group=group,
        boxes=[],
        current=None,
        alarm=False,
        follow=False,
        proposed=dict(ready=True, total=extra, extra=extra),
    )


class ReplayMetrics(unittest.TestCase):
    def test_boundary_is_incremental_by_event_across_viewpoints(self):
        counts = run(
            [
                row(0, extra=BOX),
                row(59, extra=BOX),
                row(60, extra=BOX, group="west"),
                row(60, event="second", current=BOX),
                row(61, event="third", extra=BOX),
                row(0, event="fourth", marked=False, extra=BOX),
            ]
        )
        self.assertEqual(
            counts["events"],
            dict(
                all=4,
                annotated=3,
                unannotated=1,
                annotated_within_60=2,
                without_annotation_within_60=2,
            ),
        )
        self.assertEqual(counts["early"]["methods"]["proposed"]["events"], 1)
        self.assertEqual(counts["edge"]["methods"]["proposed"]["events"], 2)
        self.assertEqual(counts["edge"]["methods"]["proposed"]["added_events"], 1)
        self.assertEqual(counts["inclusive"]["methods"]["proposed"]["events"], 2)
        self.assertEqual(counts["timeline"]["methods"]["proposed"]["events"], 3)
        self.assertEqual(counts["timeline"]["methods"]["current"]["events"], 1)
        self.assertEqual(counts["timeline"]["unannotated"], 1)
        self.assertFalse(counts["acceptance"] or counts["field_evidence"])
        self.assertEqual(counts, json.loads(json.dumps(counts, allow_nan=False)))

    def test_prior_alarm_follow_up_and_indication_only_block_matching_view(self):
        for field in ("alarm", "follow", "current"):
            with self.subTest(field=field):
                previous = row(-1, marked=False)
                previous[field] = OTHER if field == "current" else True
                previous["proposed"]["total"] = previous["current"]
                counts = run(
                    [
                        row(0, extra=BOX),
                        row(60, group="east", extra=BOX),
                        previous,
                        row(0, event="different", extra=BOX),
                    ]
                )
                self.assertEqual(
                    counts["early"]["methods"]["proposed"]["clean_events"], 1
                )
                self.assertEqual(
                    counts["inclusive"]["methods"]["proposed"]["clean_events"], 2
                )
                self.assertEqual(
                    counts["edge"]["methods"]["proposed"]["added_clean_events"], 1
                )
                self.assertEqual(
                    counts["edge"]["methods"]["proposed"]["added_events"], 0
                )

    def test_prior_candidate_is_separate_from_baseline(self):
        counts = run([row(-10, marked=False, extra=OTHER), row(0, current=BOX)])
        first = counts["early"]["methods"]
        self.assertEqual(first["current"]["clean_events"], 1)
        self.assertEqual(first["proposed"]["clean_events"], 0)
        self.assertEqual(first["proposed"]["events"], 1)
        self.assertEqual(first["proposed"]["extra_located"], 0)

    def test_iou_boundary_multiple_boxes_and_unmarked_frame(self):
        image = control(1, extra=[0.1, 0.2, 0.15, 0.3])
        image["boxes"] = [OTHER, BOX]
        below = control(2, extra=[0.1, 0.2, 0.149999, 0.3])
        below["boxes"] = [BOX]
        counts = run(additional=[image, below, control(3)])["additional"]
        self.assertEqual(counts["annotated"], 2)
        self.assertEqual(
            counts["methods"]["proposed"],
            dict(
                unavailable=0,
                marked_unavailable=0,
                indicated=3,
                marked_indicated=2,
                located=1,
                extra=3,
                extra_located=1,
            ),
        )
        self.assertNotIn("events", counts["methods"]["current"])

    def test_extra_runs_sort_by_stamp_and_never_join_incidents_or_cameras(self):
        days = [
            control(903),
            control(602),
            control(302),
            control(2),
            control(3, "west"),
            control(702, extra=None),
        ]
        counts = run(
            [
                row(-300, marked=False, extra=BOX),
                row(-301, event="next", marked=False, extra=BOX),
                row(-299, marked=False, extra=BOX),
                row(-303, marked=False, current=OTHER),
            ],
            days,
        )
        self.assertEqual(
            counts["days"]["methods"]["proposed"], dict(unavailable=0, added=5, runs=3)
        )
        self.assertEqual(
            counts["before"]["methods"]["proposed"],
            dict(unavailable=0, added=2, runs=2),
        )
        self.assertEqual(counts["before"]["frames"], 3)

    def test_unavailable_does_not_count_unannotated_or_partly_ready_events(self):
        a, b, c = (
            row(0, current=BOX),
            row(0, event="second"),
            row(0, event="third", marked=False),
        )
        for sample in (a, b, c):
            sample["proposed"]["ready"] = False
        counts = run([a, b, c, row(60, event="second")])
        stats = counts["inclusive"]["methods"]["proposed"]
        self.assertEqual(
            (
                stats["unavailable"],
                stats["marked_unavailable"],
                stats["unavailable_events"],
            ),
            (3, 2, 1),
        )
        self.assertEqual(stats["events"], 1)
        self.assertEqual(
            counts["early"]["methods"]["proposed"]["unavailable_events"], 2
        )

    def test_empty_windows_and_reserved_candidate(self):
        counts = run()
        self.assertEqual(counts["inclusive"]["methods"]["proposed"]["events"], 0)
        self.assertEqual(counts["events"]["all"], 0)
        with self.assertRaises(ValueError):
            evaluate({}, ["current"])
