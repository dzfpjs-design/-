"""Pure synthetic two-frame smoke location and camera-clock checks."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import unittest

from generic_agents.fire_neighbor_match import consider


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
A = [0.05, 0.1, 0.25, 0.3]
B = [0.5, 0.2, 0.6, 0.3]
C = [0.8, 0.6, 0.87, 0.68]


def sample(n, state=None, *, extra=(), secondary=B, change=None, **fields):
    result = dict(
        alarm=True,
        follow_up=True,
        category="alert",
        visibility="detail",
        view_stable=True,
        smoke_probability=0.82,
        box=A,
        follow_up_box=A,
        other_primary=[dict(score=0.78, box=b) for b in extra],
        secondary_box=secondary,
        secondary_score=0.68,
    )
    result.update(change or {})
    args = dict(
        anchor="first",
        primary=A,
        occupied=[A],
        result=result,
        threshold=0.5,
        stamp=START + timedelta(seconds=n),
        sha="jpeg" + str(n),
        receipt="read",
        serial=1,
        ordinal=24 * n,
        pts=n * 1_000_000,
    )
    return consider(state, **{**args, **fields})


class NeighborMatch(unittest.TestCase):
    def test_two_images_one_location_and_a_bounded_json_cursor(self):
        first, hit = sample(1)
        self.assertIsNone(hit)
        frozen = deepcopy(first)
        saved = json.loads(json.dumps(first))
        state, hit = sample(2, saved, serial=2)
        self.assertEqual(saved, frozen)
        self.assertEqual(
            hit,
            dict(
                box=B,
                kind="secondary",
                prior=dict(
                    anchor="first",
                    receipt="read",
                    serial=1,
                    ordinal=24,
                    pts=1_000_000,
                    at=(START + timedelta(seconds=1)).isoformat(),
                    sha="jpeg1",
                    primary=A,
                    box=B,
                    kind="secondary",
                ),
            ),
        )
        for n in range(3, 81):
            state, hit = sample(n, state, serial=2)
            self.assertIsNone(hit)
        self.assertEqual(len(state["seen"]), 32)
        self.assertEqual(json.loads(json.dumps(state)), state)
        for n in (81, 82):
            state, hit = sample(n, state, serial=2, secondary=C)
        self.assertEqual(hit["box"], C)

    def test_prioritized_primary_and_secondary_must_be_distinct(self):
        first, _ = sample(1, extra=[C])
        cursor, hit = sample(2, first, extra=[C])
        self.assertEqual((hit["box"], hit["kind"]), (C, "primary"))
        _, next_hit = sample(3, cursor, extra=[C], occupied=[A, C])
        self.assertEqual((next_hit["box"], next_hit["kind"]), (B, "secondary"))
        first, _ = sample(1, extra=[B])
        self.assertEqual(len(first["options"]), 1)
        _, hit = sample(2, first, extra=[B])
        self.assertEqual(hit["kind"], "primary")
        for flags in (
            dict(occupied=[A, B]),
            dict(secondary=C),
            dict(extra=[B]),
            dict(change=dict(secondary_score=0.49)),
            dict(secondary=[0.26, 0.1, 0.4, 0.25]),
            dict(secondary=[0.4, 0.1, 0.96, 0.5]),
        ):
            with self.subTest(flags=flags):
                self.assertIsNone(sample(2, sample(1)[0], **flags)[1])

    def test_primary_cannot_walk_from_anchor_or_from_previous(self):
        left, right = [0.005, 0.1, 0.205, 0.3], [0.1, 0.1, 0.3, 0.3]
        first, _ = sample(1, change=dict(box=left, follow_up_box=left))
        self.assertIsNotNone(first)
        for box in (right, [0.15, 0.1, 0.35, 0.3]):
            self.assertEqual(sample(2, first, change=dict(box=box, follow_up_box=box)), (None, None))

    def test_rejects_duplicate_and_replayed_jpegs(self):
        first, _ = sample(1)
        self.assertEqual(sample(2, first, sha="jpeg1"), (None, None))
        second, _ = sample(2, first, secondary=C)
        self.assertEqual(sample(3, second, sha="jpeg1", secondary=C), (None, None))
        for trigger in (
            dict(sha=""),
            dict(sha=b"bytes"),
            dict(anchor=""),
            dict(receipt=""),
            dict(stamp=START.replace(tzinfo=None)),
        ):
            self.assertEqual(sample(2, first, **trigger), (None, None))

    def test_breaks_cut_off_both_media_and_arrival_history(self):
        first, _ = sample(1)
        for changes in (
            dict(receipt="new"),
            dict(anchor="different"),
            dict(serial=3),
            dict(serial=False),
            dict(ordinal=24),
            dict(ordinal=0),
            dict(pts=True),
            dict(pts=1_000_000),
            dict(pts=None),
            dict(pts=-(1 << 63)),
            dict(pts=2_500_001),
            dict(pts=3_000_001),
            dict(stamp=START + timedelta(seconds=1)),
            dict(stamp=START + timedelta(seconds=3.01), pts=3_000_000),
            dict(change=dict(media_clock=dict(pts_us=2_000_000, ordinal=1))),
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(sample(2, first, **changes)[1])
        self.assertIsNotNone(sample(3, first, pts=2_500_000)[1])
        self.assertIsNotNone(sample(3, first)[1])

    def test_unavailable_or_untrusted_observation_cannot_bridge(self):
        first, _ = sample(1)
        for change in (
            dict(alarm=False),
            dict(view_stable=False),
            dict(visibility="limited"),
            dict(view_changed=True),
            dict(observation_issue="frozen"),
            dict(signal_missing=True),
            dict(comparison_failed=True),
            dict(box=None),
            dict(category="weak"),
            dict(smoke_probability=0.45),
            dict(follow_up_box=C),
            dict(secondary_score=None),
            dict(secondary_score=float("nan")),
        ):
            with self.subTest(change=change):
                self.assertEqual(sample(2, first, change=change), (None, None))
        between, hit = sample(2, first, secondary=None)
        self.assertIsNone(hit)
        self.assertIsNone(sample(3, between)[1])

    def test_grant_floor_and_malformed_positions(self):
        for options in (
            dict(threshold=0.8),
            dict(occupied=[]),
            dict(occupied=[A, None]),
            dict(threshold=0),
            dict(threshold=float("inf")),
            dict(secondary=[0.71, 0.22, 0.61, 0.14]),
        ):
            first, _ = sample(1, **options)
            self.assertIsNone(sample(2, first, **options)[1])
        for bad in ({"frame": None}, {"frame": {}}, [], True):
            self.assertEqual(sample(2, bad), (None, None))
        invalid = dict(other_primary=[dict(score=0.85, box=B)])
        first, _ = sample(1, secondary=None, change=invalid)
        self.assertIsNone(sample(2, first, secondary=None, change=invalid)[1])

    def test_wide_alarm_does_not_let_its_own_region_become_a_second_place(self):
        lead = [0.01, 0.01, 0.41, 0.61]
        kwargs = dict(
            primary=lead, occupied=[lead], change=dict(box=lead, follow_up_box=lead, category="broad")
        )
        first, _ = sample(1, **kwargs)
        self.assertEqual(sample(2, first, **kwargs)[1]["box"], B)
        self.assertIsNone(sample(2, first, secondary=[0.42, 0.1, 0.44, 0.15], **kwargs)[1])
