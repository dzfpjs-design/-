"""Synthetic reviews plus an opt-in check of agency identities and capture clocks only."""

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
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
    def test_registry_overlap_requires_exact_identity(self):
        original = dict(FIRES[0], FireDiscoveryDateTime=1000, OBJECTID=7, mapLatitude=33.5)
        newer = dict(FIRES[0], IrwinID="{"+A+"}", FireDiscoveryDateTime=1000, OBJECTID=12)
        rows = units.merge_registries([[original], [newer, FIRES[1]]])
        self.assertEqual(units.identities(rows, [A, B]), {A: "A", B: "B"})
        with self.assertRaisesRegex(ValueError, "Duplicate IRWIN"):
            units.merge_registries([[original, newer]])
        for changes in (dict(FireDiscoveryDateTime=1001), dict(IsValid=True),
                        dict(CpxID=C), dict(UniqueFireIdentifier="other")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "Conflicting WFIGS"):
                units.merge_registries([[original], [dict(newer, **changes)]])

    def test_reused_dispatch_keeps_both_identities_and_blocks_only_those_claims(self):
        rows = units.merge_registries([FIRES[:2], [dict(FIRES[2], UniqueFireIdentifier="A")]])
        self.assertEqual(units.identities(rows, [B]), {B: "B"})
        for identity in (A, C):
            with self.assertRaisesRegex(ValueError, "Not a unique"):
                units.identities(rows, [identity])
        with self.assertRaisesRegex(ValueError, "Unregistered"):
            units.identities(rows, [str(UUID(int=4))])

    @unittest.skipUnless(os.getenv("GA_FIRE_OPENED_ROOT"), "Requires verified offline registries")
    def test_all_capture_and_opened_ids_have_unique_official_matches(self):
        from scripts import fire_opened_crosscheck

        root = Path(os.environ["GA_FIRE_OPENED_ROOT"]).resolve()
        cameras = units.capture_index(root)
        expected = {v["identity"]: v["dispatch"] for v in cameras.values()}
        opened, _, _ = fire_opened_crosscheck.opened(root)
        baseline = {units.canonical(r["IrwinID"]) for r in units.development_registry(root)}
        self.assertEqual((len(expected), len(opened)), (113, 37))
        self.assertEqual((len(expected.keys()-baseline), len(opened-baseline)), (107, 6))
        merged = units.registry(root)
        self.assertEqual(len(merged), 19168)
        self.assertEqual(units.identities(merged, expected), expected)
        self.assertEqual(set(units.identities(merged, opened)), opened)

    def test_original_clock_index_reads_both_batches_without_any_footage(self):
        start = int(datetime(2023, 1, 4, 8, tzinfo=timezone.utc).timestamp())
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            first, second = (root / name / "clocks" for name in ("新火情留出-1221", "新火情补充-1222"))
            clips = root / "首分钟候选复查-1220/archive/index.json"
            archive = root / "林区远景细节-1222/同视场分组/holdout.json"
            for path in (first, second, clips.parent, archive.parent):
                path.mkdir(parents=True)
            rows, prior, blocks = [], [], {}
            for i in range(113):
                uid = str(UUID(int=i+1))
                stem = f"20230104_North{i}_Q1"
                raw = "".join(f"{start+i+30*n}.jpg\n" for n in range(180)).encode()
                path = (first if i < 86 else second) / (stem + ".txt")
                path.write_bytes(raw)
                source = digest(stem)
                blocks[uid] = str(i % 41)
                rows.append(dict(sha256=source, stem=stem, day="20230104", reported=start+1800,
                                 clock=sha256(raw).hexdigest(), instrument=f"North{i}", irwin=uid,
                                 official_id=str(i), field_evidence=False, acceptance=False,
                                 visible_smoke=None, first_visible=None))
                if i < 86:
                    prior.append(dict(stem=stem, sha256=source))
            clips.write_bytes(encode(prior))
            pack = dict(clips=digest(prior), events=rows, blocks=blocks)
            archive.write_bytes(encode(pack))
            with patch.object(units, "HOLDOUT", digest(pack)), patch.object(units, "CLIPS", digest(prior)):
                records = units.capture_index(root)
                self.assertEqual(len(records), 113)
                self.assertEqual(records[rows[85]["sha256"]]["epochs"][0], start+85)
                self.assertEqual(records[rows[86]["sha256"]]["station"], "north86")
                self.assertEqual(records[rows[-1]["sha256"]]["epochs"][-1], start+112+30*179)
                path.write_bytes(raw.replace(str(start+112).encode(), str(start+113).encode(), 1))
                with self.assertRaisesRegex(ValueError, "Source changed"):
                    units.capture_index(root)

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
        # Independent metadata snapshot, deliberately detached from editable
        # links, relative timestamps and the packets that are being reviewed.
        self.captures = {
            c["source_sha256"]: dict(
                epochs=[p["epoch"] for p in self.rows[c["id"]]],
                station=self.links[c["id"]]["camera"],
                identity=units.canonical(self.links[c["id"]]["irwin"]),
                dispatch=self.links[c["id"]]["dispatch"], block=c["group"],
            ) for c in self.review["cases"]
        }
        captures = patch.object(units, "capture_index", return_value=self.captures)
        captures.start()
        self.addCleanup(captures.stop)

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

    def test_other_registered_identity_is_disputed_not_a_new_incident(self):
        self.fixture()
        self.links[X].update(irwin=C, dispatch="C")
        # C exists, but neither presence in a catalog nor a newly sealed
        # comparison authorizes assigning this camera's smoke to C.
        with patch.object(units, "registry", return_value=FIRES):
            report = units.reviewed(self.out, self.out, self.dossier())
        self.assertEqual(report["conflicting_links"], [X])
        self.assertEqual(report["unlinked"], [X])
        self.assertNotIn(C, report["events"])
        self.assertEqual(report["events"][A]["cases"], [Y])
        self.assertEqual(report["events"][A]["blockers"], ["identity_conflict"])
        self.assertEqual(report["events"][A]["arms"]["temporal"]["status"], "quarantined")
        self.assertEqual(report["events"][B]["blockers"], [])

    def test_camera_and_every_epoch_are_bound_to_source_not_the_resealed_dossier(self):
        self.fixture()
        with patch.object(units, "registry", return_value=FIRES):
            self.links[X]["camera"] = self.links[X]["camera"].upper()
            lock = self.dossier()
            self.assertEqual(units.reviewed(self.out, self.out, lock)["conflicting_links"], [])
            with patch.dict(self.links[X], camera="Other-Camera"), self.assertRaisesRegex(
                    ValueError, "Camera does not match"):
                units.reviewed(self.out, self.out, self.dossier())
            lock = self.dossier()
            original = self.captures[self.links[X]["source_sha256"]]
            epochs = original["epochs"]
            for moved in ([t+86400 for t in epochs], epochs[:-1]+[epochs[-1]+1], epochs[:-1]):
                with patch.dict(original, epochs=moved), self.assertRaisesRegex(ValueError, "Camera clock"):
                    units.reviewed(self.out, self.out, lock)
            with patch.dict(original, block="different"), self.assertRaisesRegex(ValueError, "block changed"):
                units.reviewed(self.out, self.out, lock)

    def test_unidentified_link_and_unknown_prior_use_still_prevent_credit(self):
        self.fixture()
        self.links[X].update(irwin=None, dispatch=None)
        self.used["development"][0]["irwin"] = None
        with patch.object(units, "registry", return_value=FIRES):
            result = units.reviewed(self.out, self.out, self.dossier())
        self.assertEqual(result["unlinked"], [X])
        self.assertEqual(result["conflicting_links"], [])
        self.assertEqual(result["blockers"]["unresolved_usage_identity"], 2)
        self.assertEqual(result["status_counts"]["temporal"], {"quarantined": 2})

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
