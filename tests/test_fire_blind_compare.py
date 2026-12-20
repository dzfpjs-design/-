"""Clock, provenance, censoring and replay recovery. No real holdout files required."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import fire_blind_compare as c, fire_blind_infer as f
from tests.test_fire_blind_store import archive, request, X
from scripts.fire_blind_store import Store

LEFT = [0.1, 0.1, 0.3, 0.3]
RIGHT = [0.7, 0.7, 0.9, 0.9]


def prediction(t, box=None, pair=None, special=None):
    def value(b):
        return dict(response=b is not None, box=b)

    return dict(
        epoch=t,
        sha256=f.digest(t),
        yolo11n=value(box),
        temporal=value(box),
        smokeynet=None
        if pair is None
        else dict(**value(special), gap=t - pair, previous=f.digest(pair)),
    )


def marked(rows, boxes, kind="smoke", group="day"):
    return dict(
        kind=kind,
        group=group,
        gap=None,
        frames={
            r["epoch"]: (
                "smoke" if r["epoch"] in boxes else "unknown",
                boxes.get(r["epoch"], []),
                r["sha256"],
            )
            for r in rows
        },
    )


class Compare(unittest.TestCase):
    def test_fixed_grid_geometric_upper_bound_is_separate(self):
        from scripts.fire_blind_inspect import grid_limit

        views = [
            dict(
                rows=[dict(marks=[LEFT]), dict(marks=[]), dict(marks=[[0, 0, 0.5, 1]])]
            )
        ]
        self.assertEqual(
            grid_limit(views, [[0, 0, 1, 1]]),
            dict(frames=2, attainable=1, best=0.5, too_small=1),
        )

    def test_moving_target_does_not_credit_old_box_or_plus_61(self):
        p = [
            prediction(40),
            prediction(100, None, 40),
            prediction(160, LEFT, 100, RIGHT),
            prediction(161, RIGHT, 100, RIGHT),
        ]
        labels = marked(p, {100: [LEFT], 160: [RIGHT], 161: [RIGHT]})
        out = c.score({X: p}, {X: labels}, "development")
        minute = out["first_minute"]["common"]
        self.assertEqual((minute["units"], minute["marked_frames"]), (1, 2))
        self.assertEqual(minute["yolo11n"]["response"], 1)
        self.assertEqual(minute["yolo11n"]["iou50"], 0)
        self.assertEqual(out["by_frame"]["yolo11n"]["iou50"], 1)
        self.assertEqual(out["details"][X]["common"]["smokeynet"]["iou50"], 60)
        self.assertEqual(out["timing"]["no_lower_bound"], 1)
        self.assertIsNone(out["independent_fires"])
        self.assertFalse(out["field_evidence"] or out["acceptance"])

    def test_common_does_not_move_origin_or_drop_unknowns(self):
        rows = [
            prediction(0, LEFT),
            prediction(80, LEFT),
            prediction(90),
            prediction(150, LEFT, 90, LEFT),
        ]
        out = c.score(
            {X: rows}, {X: marked(rows, {80: [LEFT], 150: [LEFT]})}, "development"
        )
        self.assertEqual(out["before_first_mark"]["temporal"]["responses"], 1)
        self.assertEqual(out["first_minute"]["common"]["units"], 0)
        self.assertEqual(out["first_minute"]["all"]["units"], 1)
        self.assertEqual(out["first_minute"]["all"]["smokeynet"]["available"], 0)
        self.assertEqual(out["timing"]["unresolved_within_minute"], 1)
        self.assertEqual(out["frames"]["unknown"], 2)
        self.assertEqual(out["paired"]["missing"], 3)

    def test_early_and_late_cameras_do_not_reset_archive_day(self):
        a = [prediction(20), prediction(80, None, 20)]
        b = [prediction(100), prediction(160, LEFT, 100, LEFT)]
        out = c.score(
            {"a": a, "b": b},
            {"a": marked(a, {80: [LEFT]}), "b": marked(b, {160: [LEFT]})},
            "development",
        )
        self.assertEqual(out["first_minute"]["all"]["units"], 2)
        self.assertEqual(out["first_minute"]["all"]["temporal"]["iou50"], 1)
        self.assertEqual(out["archive_dates"]["all"]["units"], 1)
        self.assertEqual(out["archive_dates"]["all"]["temporal"]["iou50"], 0)

    def test_no_credit_for_coarse_region_and_no_unknown_as_control(self):
        self.assertEqual(
            c.match(dict(response=True, box=[0, 0, 1, 1]), [LEFT]),
            (True, False, True, False),
        )
        p = [prediction(10, LEFT), prediction(20, LEFT)]
        labels = marked(p, {}, kind="uncertain")
        for t in (10, 20):
            labels["frames"][t] = ("uncertain", [], None)
        out = c.score({X: p}, {X: labels}, "reviewed")
        self.assertEqual(out["controls"]["clear"]["temporal"], {})
        self.assertNotIn("archive_dates", out)
        labels["kind"] = "clear"
        for t in (10, 20):
            labels["frames"][t] = ("clear", [], None)
        out = c.score({X: p}, {X: labels}, "reviewed")
        self.assertEqual(out["controls"]["clear"]["temporal"]["responding_views"], 1)
        self.assertEqual(out["controls"]["clear"]["temporal"]["responses"], 2)
        self.assertEqual(out["controls"]["clear"]["smokeynet"]["eligible_views"], 0)

    def test_bad_pairs_duplicate_source_and_shifted_marks(self):
        p = [prediction(0), prediction(60, LEFT, 0, LEFT)]
        label = marked(p, {60: [LEFT]})
        with self.assertRaisesRegex(ValueError, "Repeated capture"):
            c.score({"a": p, "b": p}, {"a": label, "b": label}, "development")
        for k in ("epoch", "sha256", "previous"):
            changed = deepcopy(p)
            if k == "previous":
                changed[1]["smokeynet"]["previous"] = p[1]["sha256"]
            else:
                changed[1][k] = 123
            with self.assertRaises(ValueError):
                c.score({X: changed}, {X: label}, "development")

    def test_past_only_nearest_unique_size_and_inclusive_edges(self):
        history = [
            (40, 1, "a"),
            (60, 1, "b"),
            (50, 1, "c"),
            (51, 2, "d"),
            (120, 1, "e"),
        ]
        self.assertEqual(f.prior(history, 110, 1, "c"), history[0])
        self.assertEqual(f.prior(history, 108, 1, "f"), history[2])
        self.assertEqual(f.prior(history[:1], 88, 1, "z"), history[0])
        self.assertEqual(f.prior(history[:1], 112, 1, "z"), history[0])
        self.assertIsNone(f.prior(history, 133, 1, "f"))

    def test_unresolved_roles_stop_before_loading_models_and_export_hides_comments(
        self,
    ):
        a = archive()
        with TemporaryDirectory() as tmp, patch.object(c, "replay") as replay:
            tmp = Path(tmp)
            store = Store(tmp / "db", a.manifest)
            for role in ("a", "b"):
                for k in a.clips:
                    for i in range(4):
                        store.delivered(role, k, i)
                    verdict = "smoke" if role == "a" or k != X else "clear"
                    store.save(role, k, request(verdict, note="keep secret"))
                with self.assertRaisesRegex(ValueError, "adjudication"):
                    c.compare(tmp, tmp / "out", 1, archive=a, store=store)
                replay.assert_not_called()
            for i in range(4):
                store.delivered("judge", X, i)
            store.save("judge", X, request("smoke", note="keep secret"))
            view = c.review_labels(c.closed(a, store))[X]
            self.assertNotIn("keep secret", str(view))
            self.assertEqual(view["frames"][1057][0], "smoke")
            self.assertEqual(view["frames"][1073], ("clear", [], None))

    def test_incomplete_resume_broken_digest_and_clock(self):
        h = f.digest(42)
        good = f.Sequence(X, (42,), (h,), Path("."), ("frame.jpg",))
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / (X + ".json")
            body = dict(run=h, id=X, rows=[prediction(42)])
            key = f.freeze(path, body)
            self.assertIsNone(f.cached(folder, good, h))
            self.assertEqual(key, f.freeze(path, body))
            f.freeze(path.with_suffix(".sha256"), key)
            self.assertEqual(f.cached(folder, good, h), body["rows"])
            with self.assertRaises(ValueError):
                f.cached(folder, good, "other run")
            with self.assertRaises(ValueError):
                f.freeze(path, dict(run="other"))
            path.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "Damaged"):
                f.cached(folder, good, h)
            with self.assertRaisesRegex(ValueError, "camera time"):
                f.Sequence(X, (42, 42), (h, h), Path("."), ("a", "b")).identity()
            with self.assertRaisesRegex(ValueError, "Repeated source"):
                f.replay(
                    folder,
                    folder,
                    [f.Sequence(X, (41, 42), (h, h), folder, ("a", "b"))],
                    {},
                    1,
                )
