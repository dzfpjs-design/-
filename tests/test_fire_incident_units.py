"""Synthetic review DB, scores and registry. Never open any real reserved pack."""

from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch
from uuid import UUID

from scripts import fire_incident_units as units
from scripts.fire_blind_infer import ARMS, digest, encode
from tests import test_fire_blind_intervals as example
from tests.test_fire_blind_compare import RIGHT
from tests.test_fire_blind_store import X, Y, Z

A, B, C = (str(UUID(int=i)) for i in (1, 2, 3))
FIRES = [
    dict(
        IrwinID=k,
        UniqueFireIdentifier=s,
        IsValid=1,
        CpxID=None,
        IncidentTypeCategory="WF",
    )
    for k, s in ((A, "A"), (B, "B"), (C, "C"))
]


def usage():
    used = dict(
        irwin=C,
        source_sha256=digest("old"),
        frame_sha256=digest("pix"),
        camera="elsewhere",
        epoch=540,
        group="e" * 32,
    )
    return dict(
        weights={k: [used.copy()] for k in units.WEIGHTS},
        development=[used.copy()],
        calibration=[used.copy()],
    )


class IncidentTests(unittest.TestCase):
    def fixture(self, locations=None, answers=None):
        self.known = (set(), set(), set())
        exposure = patch.object(units, "opened", return_value=self.known)
        exposure.start()
        self.addCleanup(exposure.stop)
        f = example.CaptureIntervals()
        shape = patch.object(units, "ARCHIVE_SHAPE", (3, 2))
        shape.start()
        self.addCleanup(shape.stop)
        manifest = deepcopy(example.MANIFEST)
        for c in manifest["cases"]:
            c["times"] = example.TIMES.copy()
        manifest["seal"] = digest([units.HOLDOUT, manifest["cases"]])
        with patch.object(example, "MANIFEST", manifest):
            f.setUp()
        self.addCleanup(f.doCleanups)
        self.out = f.folder
        f.run_fixture(
            answers or {k: example.answer() for k in (X, Y, Z)},
            locations or {X: {20: RIGHT, 59: RIGHT}, Y: {60: RIGHT}, Z: {61: RIGHT}},
        )
        self.review = f.snapshot

        def load(name):
            return json.loads((f.folder / (name + ".json")).read_bytes())

        self.score = load("comparison")
        self.rows = {k: load(k)["rows"] for k in (X, Y, Z)}
        self.links = {}
        for case in f.snapshot["cases"]:
            key = case["id"]
            t = case["first_visible_epoch"]
            self.links[key] = dict(
                irwin=("{" + A.upper() + "}") if key == Y else B if key == Z else A,
                dispatch="B" if key == Z else "A",
                camera="camera-" + key[0],
                source_sha256=case["source_sha256"],
                epoch=t,
                frame_sha256=next(
                    row["sha256"] for row in self.rows[key] if row["epoch"] == t
                ),
            )
        self.used = usage()

    def report(self):
        return units.join(
            self.review, self.score, self.links, self.rows, FIRES, self.used, self.known
        )

    def test_aliases_multicamera_and_same_frame(self):
        self.fixture()
        result = self.report()
        self.assertEqual(
            (result["registered"], result["visible"], result["views"]), (2, 2, 3)
        )
        rows = result["events"]
        self.assertEqual(rows[A]["cases"], [X, Y])
        self.assertEqual(
            rows[A]["arms"]["temporal"],
            dict(status="within_bound", from_first_visible=39, from_last_clear=59),
        )
        self.assertEqual(rows[B]["arms"]["temporal"]["status"], "crosses_60")
        self.assertIsNone(result["independent_fires"])
        self.assertFalse(result["acceptance"])
        self.assertIsNone(result["notification_seconds"])

    def test_same_dependency_block_can_include_different_ids(self):
        self.fixture()
        self.links[Y].update(irwin=B, dispatch="B")
        self.assertEqual(self.report()["events"][B]["cases"], [Y, Z])

    def test_duplicate_clip_and_clock_cannot_be_split(self):
        self.fixture()
        self.links[Y]["camera"] = self.links[X]["camera"].upper()
        with self.assertRaises(ValueError):
            self.report()
        self.links[Y]["camera"] = "c4"
        self.review["cases"][1]["source_sha256"] = self.links[Y]["source_sha256"] = (
            self.links[X]["source_sha256"]
        )
        with self.assertRaises(ValueError):
            self.report()

    def test_unregistered_and_ambiguous_identity_rejected(self):
        self.fixture()
        for changes in (
            dict(irwin=str(UUID(int=99))),
            dict(dispatch="B"),
            dict(source_sha256=digest("swapped")),
            dict(frame_sha256=self.links[Z]["frame_sha256"]),
            dict(epoch=1001),
            dict(approved=True),
        ):
            with patch.dict(self.links[X], changes), self.assertRaises(ValueError):
                self.report()
        with self.assertRaises(ValueError):
            units.identities(FIRES + [dict(FIRES[0], IrwinID=C)], [A])
        self.links[X].update(irwin=None, dispatch=None)
        self.assertEqual([X], self.report()["unlinked"])
        del self.links[X]
        with self.assertRaises(ValueError):
            self.report()

    def test_development_training_and_camera_overlap(self):
        self.fixture()
        for key, value, reason in (
            ("irwin", A, "incident_overlap"),
            ("camera", "CAMERA-1", "camera_day_overlap"),
            ("frame_sha256", self.rows[X][-1]["sha256"], "frame_overlap"),
            ("source_sha256", self.links[X]["source_sha256"], "source_overlap"),
            ("group", self.review["cases"][0]["group"], "dependency_overlap"),
        ):
            with patch.dict(self.used["development"][0], {key: value}):
                row = self.report()["events"][A]
                self.assertIn(reason, row["blockers"])
                self.assertEqual("quarantined", row["arms"]["temporal"]["status"])
        self.used["weights"][units.WEIGHTS[0]] = []
        self.assertIn("usage_missing", self.report()["blockers"])
        self.used["clean"] = True
        with self.assertRaises(ValueError):
            self.report()

    def test_unbounded_or_incomplete_review_never_counts_as_timely(self):
        self.fixture(
            answers={
                X: example.answer(last_clear=None),
                Y: example.answer(),
                Z: example.answer(uncertain=(59,)),
            }
        )
        table = self.report()["events"]
        self.assertIn("unbounded_start", table[A]["timing"])
        self.assertIn("missing_truth", table[B]["timing"])
        self.assertTrue(
            all(t["arms"]["temporal"]["status"] == "unresolved" for t in table.values())
        )

    def test_later_camera_may_not_reset_clock(self):
        self.fixture(locations={X: {}, Y: {80: RIGHT}, Z: {}})
        for case in self.review["cases"]:
            if case["id"] == Y:
                for k in ("start_epoch", "first_visible_epoch", "last_clear_epoch"):
                    case[k] += 10
                for m in case["first_minute"]:
                    m["epoch"] += 10
        self.score["details"][Y]["first"] += 10
        self.links[Y]["epoch"] += 10
        for row in self.rows[Y]:
            row["epoch"] += 10
        entry = self.report()["events"][A]["arms"]["temporal"]
        self.assertEqual(entry["from_first_visible"], 70)
        self.assertEqual(entry["status"], "no_match")

    def test_sampling_gap_and_truncation(self):
        self.fixture()
        self.review["cases"][0]["times"] = [0, 20, 81]
        self.review["cases"][1]["times"] = [0, 20, 61]
        row = self.report()["events"][A]
        self.assertEqual(row["timing"], ["sampling_gap", "truncated"])
        self.assertEqual(row["arms"]["temporal"]["status"], "unresolved")

    def test_prior_development_omitted_from_usage_is_still_excluded(self):
        self.fixture()
        self.known[0].add(A)
        self.known[1].add(self.rows[Z][1]["sha256"])
        with patch.object(units, "registry", return_value=FIRES):
            result = units.reviewed(self.out, self.out, self.dossier())
        self.assertIn("incident_overlap", result["events"][A]["blockers"])
        self.assertIn("frame_overlap", result["events"][B]["blockers"])
        self.assertEqual(result["status_counts"]["temporal"], {"quarantined": 2})

    def dossier(self):
        def write(name, obj):
            raw = encode(obj)
            (self.out / (name + ".json")).write_bytes(raw)
            return sha256(raw).hexdigest()

        plan = json.loads((self.out / "plan.json").read_bytes())
        plan["recipe"] = dict(
            arms=list(ARMS), weights=units.WEIGHTS, thresholds=[0.9, 0.5]
        )
        pin = write("plan", plan)
        for case, rows in self.rows.items():
            block = write(case, dict(run=pin, id=case, rows=rows))
            (self.out / (case + ".sha256")).write_bytes(encode(block))
        score = deepcopy(self.score)
        score["index"] = write(
            "index", dict(run=pin, views={k: digest(v) for k, v in self.rows.items()})
        )
        lock = dict(
            plan=pin,
            comparison=write("comparison", score),
            links=write("links", self.links),
            usage=write("usage", self.used),
            export=write("export", self.review),
        )
        return write("incident-lock", lock)

    def test_immutable_dossier_replays_review_and_packets(self):
        self.fixture()
        lock = self.dossier()
        with patch.object(units, "registry", return_value=FIRES):
            data = units.reviewed(self.out, self.out, lock)
            self.assertEqual(data["visible"], 2)
            self.assertNotIn("private", json.dumps(data))
            with self.assertRaises(ValueError):
                units.reviewed(self.out, self.out, digest("forged"))
            (self.out / (Y + ".json")).write_bytes(b"{}")
            with self.assertRaises(ValueError):
                units.reviewed(self.out, self.out, lock)
            lock = self.dossier()
            (self.out / "links.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                units.reviewed(self.out, self.out, lock)

    def test_missing_model_access_does_not_admit_other_packs(self):
        self.fixture()
        original = deepcopy(self.review)
        units.check_export(original)
        for changes in (
            dict(seal=digest("unrelated")),
            dict(allow_model_access=False),
            dict(clock="relative_camera_seconds"),
            dict(allow_model_access=True, seal=digest("forged")),
        ):
            with self.assertRaises(ValueError):
                units.check_export(dict(original, **changes))
        del original["cases"][0]["reviews"]["b"]
        with self.assertRaises(ValueError):
            units.check_export(original)

    def test_unlocked_review_or_fabricated_timing_rejected(self):
        self.fixture()
        with patch.object(units, "registry", return_value=FIRES):
            with self.assertRaises(ValueError):
                units.reviewed(self.out, self.out, None)
            self.score["details"][X]["all"]["temporal"]["iou50"] = 0
            with self.assertRaises(ValueError):
                units.reviewed(self.out, self.out, self.dossier())
            self.review.update(allow_model_access=False)
            with self.assertRaises(ValueError):
                units.reviewed(self.out, self.out, self.dossier())
