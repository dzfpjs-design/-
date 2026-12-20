"""Synthetic review tests; never read the private blind footage."""

from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from scripts import fire_blind_compare as comparison
from scripts import fire_blind_intervals as intervals
from scripts import fire_blind_store as store
from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import Sequence, prior
from scripts.fire_blind_server import Frames
from scripts.fire_projectx_ptz import segments, parse
from scripts.fire_projectx_review import ReviewViews, View, load_views
from scripts.fire_projectx_views import times_for, verify_spans


ID = "a" * 32
GROUP = "b" * 32
DIGEST = "c" * 64
TIMES = [0, 45.01, 65.07, 105, 105.01, 105.02]
BOX = [[0.25, 0.25, 0.50, 0.50]]


def rows():
    start = datetime(2018, 1, 1)
    return [
        [i, i * 50, (start + timedelta(seconds=t)).isoformat(), [1, 2, 3]]
        for i, t in enumerate(TIMES)
    ]


def manifest(times):
    return dict(seal=DIGEST, cases=[dict(id=ID, group=GROUP, times=times)])


def packet():
    return dict(
        version=0,
        request_id=uuid4().hex,
        submit=True,
        answer=dict(
            verdict="smoke",
            frame=4,
            seen=list(range(5)),
            first=1,
            last_clear=0,
            boxes=BOX,
            note="",
            followup=[dict(frame=i, verdict="smoke", boxes=BOX) for i in (2, 3, 4)],
        ),
    )


class CaptureTime(TestCase):
    def test_clock_ptz_and_source_boundaries(self):
        records = rows()
        self.assertEqual(times_for(records), TIMES)
        self.assertEqual(verify_spans(records, [[0, 5]]), set(range(6)))
        for spans in ([[0, 2], [2, 5]], [[1, 1]], [[0, 6]], [[-1, 5]]):
            with self.assertRaises(ValueError):
                verify_spans(records, spans)
        for field, val in (
            (0, 5),
            (1, 0),
            (2, "2018-01-01T00:00:59.999"),
            (2, "2018-01-01T00:01:00.010"),
            (3, [1, 2, 4]),
            (3, None),
        ):
            data = rows()
            data[1][field] = val
            with self.assertRaises(ValueError):
                verify_spans(data, [[0, 5]])

    def test_missing_pose_or_changed_zoom_is_a_break(self):
        a = parse("X:-135.05 Y:-0.65 Z:1.0")
        b = parse("X:-135.05 Y:-0.65 Z:9.2")
        self.assertEqual(a, (-135.05, -0.65, 1))
        for text in ("X:-135.05 Y:-0.65 Z:?.0", "X:-135.05 Y:-91.00 Z:1.0"):
            self.assertIsNone(parse(text))
        self.assertEqual(
            segments([a, a, None, a, a, b, b, b, b], [[0, 6], [7, 8]]),
            [[0, 1], [3, 4], [5, 6], [7, 8]],
        )

    def test_invalid_subticks_and_nonfinite_times(self):
        for n in [True, 0.001, float("inf"), float("nan"), 10**20, 0.1 + 0.2]:
            with self.assertRaises(store.Error):
                store._manifest(manifest([0, n]))

    def test_paired_history_limits_and_exact_prior(self):
        old = (45.01, (1, 1), "old")
        for end, valid in [(93, False), (93.01, True), (117.01, True), (117.02, False)]:
            self.assertEqual(prior([old], end, (1, 1), "new"), old if valid else None)
        self.assertIsNone(prior([old], 105.01, (1, 1), "old"))
        self.assertEqual(
            prior([(45.02, (1, 1), "far"), old], 105.01, (1, 1), "new"), old
        )

    def test_roundtrip_a_real_second_boundary(self):
        with TemporaryDirectory() as space:
            root = Path(space)
            data = manifest(TIMES)
            clock = tuple(1600000000 + t for t in TIMES)
            archive = Archive(data, {ID: Clip(root, DIGEST, clock)})
            db = store.Store(root / "draft", data)
            for role in ("a", "b"):
                for i in range(5):
                    db.delivered(role, ID, i)
                for mutation in ("drop", "add"):
                    wrong = packet()
                    follow = wrong["answer"]["followup"]
                    if mutation == "add":
                        follow.append(dict(frame=5, verdict="clear", boxes=[]))
                    else:
                        follow.pop()
                    with self.assertRaises(store.Error):
                        db.save(role, ID, wrong)
                db.save(role, ID, packet())
            db.backup(root / "copy")
            saved = archive.snapshot(store.Store(root / "copy", data))
            view = saved["cases"][0]
            self.assertEqual(view["gap_seconds"], 45.01)
            self.assertEqual(
                [f["elapsed"] for f in view["first_minute"]], [0, 20.06, 59.99, 60]
            )
            self.assertEqual(intervals._sequence(view).epochs, clock)
            self.assertEqual(
                comparison.review_labels(saved)[ID]["frames"][clock[5]][0], "unknown"
            )
            self.assertEqual(
                intervals._interval(14.99, 45.01, available=True, unresolved=False)[
                    "status"
                ],
                "at_60",
            )

    def test_same_source_multiple_slices_no_alias_or_model_access(self):
        with TemporaryDirectory() as space:
            root = Path(space)
            for n in range(6):
                (root / f"{n}.jpg").write_bytes(bytes([n]))

            def make(n):
                return View(
                    root,
                    DIGEST,
                    (0, 1),
                    n,
                    tuple(sha256(bytes([i])).hexdigest() for i in (n, n + 1)),
                    tuple(rows()[n : n + 2]),
                )

            frames = Frames()
            first, later = make(0), make(4)
            self.assertEqual(frames.get(later, 0), b"\x04")
            self.assertEqual(frames.get(first, 0), b"\x00")
            path = root / "4.jpg"
            path.write_bytes(b"x")
            with self.assertRaises(store.Error) as problem:
                frames.get(later, 0)
            self.assertEqual(problem.exception.status, 503)
            path.write_bytes(b"\x04")
            self.assertEqual(frames.get(later, 0), b"\x04")
            seq = Sequence(ID, later.epochs, (DIGEST,), video=later)
            with self.assertRaises(ValueError):
                seq.identity()
            with self.assertRaises(ValueError):
                next(seq.frames())
            with self.assertRaisesRegex(ValueError, "Review-only"):
                comparison.closed(ReviewViews(manifest([0, 1]), {ID: later}), None)
            with self.assertRaisesRegex(ValueError, "Review-only"):
                comparison.review_labels(dict(allow_model_access=False))
            (root / "views.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                load_views(root, bytes(32))
