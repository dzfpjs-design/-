"""Synthetic blind review/camera-time checks. No real media, model or field source."""

from copy import deepcopy
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from uuid import uuid4
import unittest
from unittest.mock import patch

from scripts import fire_blind_compare as compare, fire_blind_intervals as intervals
from scripts.fire_blind_infer import digest, freeze
from scripts.fire_blind_store import Store
from tests.test_fire_blind_compare import LEFT, RIGHT, prediction
from tests.test_fire_blind_store import MANIFEST, X, Y, Z, archive, request

TIMES = [0, 20, 59, 60, 61, 80, 81]


def answer(*, first=1, last_clear=0, uncertain=()):
    return request(
        "smoke",
        first=first,
        last_clear=last_clear,
        boxes=[LEFT],
        note="private",
        seen=list(range(len(TIMES))),
        followup=[
            dict(
                frame=i,
                verdict="uncertain" if t in uncertain else "smoke",
                boxes=[] if t in uncertain else [RIGHT],
            )
            for i, t in enumerate(TIMES)
            if i > first and t - TIMES[first] <= 60
        ],
    )


class CaptureIntervals(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        manifest = deepcopy(MANIFEST)
        for c in manifest["cases"]:
            c["times"] = TIMES.copy()
        self.archive = archive(manifest)
        self.store = Store(self.folder / "fixture.sqlite", manifest)

    def run_fixture(self, answers, places):
        for role in ("a", "b"):
            for key, packet in answers.items():
                for i in range(len(TIMES)):
                    self.store.delivered(role, key, i)
                self.store.save(role, key, {**packet, "request_id": uuid4().hex})

        def synthetic(folder, root, seqs, binding, workers):
            pin = freeze(
                folder / "plan.json",
                dict(
                    binding=binding,
                    inputs=[s.identity() for s in seqs],
                    recipe={},
                    field_evidence=False,
                    acceptance=False,
                ),
            )
            packets = {}
            for seq in seqs:
                k = seq.key
                rows = []
                for t in TIMES:
                    box = places[k].get(t)
                    row = prediction(1000 + t, box)
                    row["sha256"] = digest([k, t])
                    if t == 80:
                        row["smokeynet"] = dict(
                            response=bool(box),
                            box=box,
                            gap=60,
                            previous=digest([k, 20]),
                        )
                    rows.append(row)
                packets[k] = rows
                sha = freeze(folder / (k + ".json"), dict(run=pin, id=k, rows=rows))
                freeze(folder / (k + ".sha256"), sha)
            idx = freeze(
                folder / "index.json",
                dict(run=pin, views={k: digest(v) for k, v in packets.items()}),
            )
            return idx, packets

        with patch.object(compare, "replay", side_effect=synthetic):
            compare.compare(
                self.folder, self.folder, 1, archive=self.archive, store=self.store
            )
        self.snapshot = self.archive.snapshot(self.store)
        self.export = self.folder / "export.json"
        self.export.write_text(json.dumps(self.snapshot))
        return intervals.summarize(self.folder, self.snapshot)

    def test_same_block_is_not_one_fire_and_does_not_pool_clocks(self):
        report = self.run_fixture(
            {k: answer() for k in (X, Y, Z)},
            {X: {59: RIGHT}, Y: {60: RIGHT}, Z: {61: RIGHT}},
        )
        self.assertEqual(report["smoke_views"], 3)
        self.assertEqual(
            sorted(report["smoke_views_per_dependency_block"].values()), [1, 2]
        )
        self.assertIsNone(report["notification_seconds"])
        self.assertIsNone(report["independent_fires"])
        self.assertFalse(report["acceptance"] or report["field_evidence"])
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(report["views"][X]["block"], report["views"][Y]["block"])
        self.assertEqual(report["all"]["temporal"]["from_visible"], {"before_60": 3})
        self.assertEqual(
            report["all"]["temporal"]["from_clear"],
            {"before_60": 1, "at_60": 1, "over_60": 1},
        )
        self.assertEqual(
            report["all"]["temporal"]["status"],
            {"before_60": 1, "at_60": 1, "crosses_60": 1},
        )
        self.assertEqual(report["views"][Y]["all"]["yolo11n"]["from_visible"], 40)

    def test_no_imputed_clear_even_with_a_preceding_image(self):
        report = self.run_fixture(
            {
                X: answer(first=0, last_clear=None),
                Y: answer(last_clear=None),
                Z: answer(),
            },
            {X: {0: LEFT}, Y: {20: LEFT}, Z: {0: LEFT, 20: LEFT}},
        )
        self.assertEqual(report["no_clear_bound"], 2)
        self.assertEqual(report["all"]["temporal"]["from_visible"], {"before_60": 3})
        for k in (X, Y):
            result = report["views"][k]["all"]["temporal"]
            self.assertEqual(
                result, dict(from_visible=0, from_clear=None, status="no_clear_bound")
            )
        self.assertEqual(report["views"][Z]["all"]["temporal"]["from_clear"], 20)

    def test_wide_bracket_and_truncated_review_do_not_establish_late_alert(self):
        report = self.run_fixture(
            {k: answer(first=6) for k in (X, Y, Z)},
            {X: {81: LEFT}, Y: {}, Z: {}},
        )
        view = report["views"][X]
        self.assertTrue(view["no_following_capture"] and view["ends_before_60"])
        self.assertEqual(report["views"][Y]["all"]["temporal"]["status"], "truncated")
        self.assertEqual(
            view["all"]["temporal"],
            dict(status="crosses_60", from_visible=0, from_clear=81),
        )
        self.assertIsNone(report["notification_seconds"])

    def test_moving_smoke_60_seconds_and_no_extrapolation_beyond_window(self):
        report = self.run_fixture(
            {k: answer() for k in (X, Y, Z)},
            {X: {59: LEFT, 80: RIGHT}, Y: {81: RIGHT}, Z: {20: LEFT, 80: RIGHT}},
        )
        self.assertFalse(report["after_60_reviewed"])
        self.assertEqual(
            report["views"][X]["all"]["temporal"],
            dict(status="crosses_60", from_visible=60, from_clear=80),
        )
        self.assertEqual(report["views"][Y]["all"]["temporal"]["status"], "no_match")
        self.assertEqual(report["views"][Z]["all"]["temporal"]["from_visible"], 0)
        self.assertEqual(report["views"][Z]["common"]["temporal"]["from_visible"], 60)
        self.assertEqual(report["common"]["smokeynet"]["from_visible"], {"at_60": 2})

    def test_obscured_or_unavailable_is_not_a_miss(self):
        report = self.run_fixture(
            {
                X: answer(uncertain=[59]),
                Y: answer(first=0, last_clear=None),
                Z: request("uncertain", seen=list(range(len(TIMES)))),
            },
            {X: {59: RIGHT}, Y: {}, Z: {20: LEFT}},
        )
        self.assertNotIn(Z, report["views"])
        self.assertEqual(report["incomplete_minute"], 1)
        self.assertEqual(report["views"][X]["all"]["temporal"]["status"], "unresolved")
        self.assertEqual(
            report["views"][Y]["all"]["smokeynet"]["status"], "unavailable"
        )
        self.assertEqual(report["views"][Y]["all"]["temporal"]["status"], "no_match")

    def test_cli_is_idempotent_does_not_touch_sealed_comparison(self):
        report = self.run_fixture(
            {k: answer() for k in (X, Y, Z)}, {X: {}, Y: {}, Z: {}}
        )
        before = {p: p.read_bytes() for p in self.folder.glob("*.json")}
        with (
            patch("sys.argv", ["cli", str(self.folder), str(self.export)]),
            patch("builtins.print"),
        ):
            intervals.main()
            intervals.main()
        self.assertEqual(
            json.loads((self.folder / "capture-intervals.json").read_bytes()), report
        )
        self.assertTrue(all(p.read_bytes() == v for p, v in before.items()))

    def test_changed_review_development_plan_or_tampered_scores_are_rejected(self):
        self.run_fixture({k: answer() for k in (X, Y, Z)}, {X: {}, Y: {}, Z: {}})
        with self.assertRaises(ValueError):
            intervals.summarize(self.folder, dict(self.snapshot, seal="f" * 64))
        for name in ("comparison", "plan", X):
            path = self.folder / (name + ".json")
            data = path.read_bytes()
            doc = json.loads(data)
            if name == "comparison":
                doc["details"][X]["all"]["temporal"]["iou50"] = 0
            elif name == "plan":
                doc["binding"] = {"mode": "development"}
            else:
                doc["rows"][0]["temporal"]["response"] = True
            path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                intervals.summarize(self.folder, self.snapshot)
            path.write_bytes(data)
