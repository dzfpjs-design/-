"""No held-out images or labels. Synthetic reviews and an optional opened-index check."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_opened_crosscheck as audit
from scripts import fire_incident_units as units
from scripts.fire_blind_infer import digest
from tests import test_fire_incident_units as prior


def inventory():
    clocks, pictures = [], {}
    for name, camera, stamp, photo in (
        ("one", "Tower-E", 60, "same"),
        ("two", "tower-e", 60, "different"),
        ("three", "other", 86401, "same"),
    ):
        path = "pyronear2025/data/" + name
        clocks.append(dict(camera=camera, name=name, split="train",
                           frames=[dict(frame=name, epoch=stamp)]))
        pictures[audit.member("train/"+name)] = dict(
            time=[0], source=[path],
            frames=[dict(file=sha256(path.encode()).hexdigest()+".jpg", sha256=digest(photo))])
    joins = dict(acceptance=False, field_evidence=False,
                 registries={prior.A: {}}, views={"one": dict(id="{"+prior.A.upper()+"}")})
    return clocks, pictures, joins


class CrosscheckTests(TestCase):
    def test_unlinked_exposures_and_aliases_still_block(self):
        (events, frames, days), counts = audit._cite(*inventory())
        self.assertEqual(events, {prior.A})
        self.assertEqual(frames, {digest("same"), digest("different")})
        self.assertEqual(days, {("tower-e", "1970-01-01"), ("other", "1970-01-02")})
        self.assertEqual(counts["seconds_with_multiple_hashes"], 1)
        self.assertEqual(counts["hashes_with_multiple_camera_seconds"], 1)
        self.assertEqual(counts["linked_sequences"], 1)
        self.assertEqual(counts["exposures"], 3)

    def test_changed_binding_not_silently_dropped(self):
        for issue in ("missing", "time", "file", "source", "id", "flags", "link"):
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                clocks, pictures, joins = inventory()
                picture = next(iter(pictures.values()))
                if issue == "missing":
                    pictures.popitem()
                elif issue == "time":
                    picture["time"][0] += 1
                elif issue == "file":
                    picture["frames"][0]["file"] = "changed.jpg"
                elif issue == "source":
                    clocks[0]["frames"][0]["frame"] = "elsewhere"
                elif issue == "id":
                    joins["views"]["one"]["id"] = prior.B
                elif issue == "flags":
                    joins["field_evidence"] = True
                else:
                    joins["views"]["absent"] = joins["views"].pop("one")
                audit._cite(clocks, pictures, joins)

    def test_pins_and_linked_directories(self):
        with TemporaryDirectory() as directory:
            d = Path(directory).resolve()
            real = d / "real"
            real.mkdir()
            (real/"file").write_bytes(b"{}")
            (d/"alias").symlink_to(real, target_is_directory=True)
            self.assertEqual(audit._file(d,"real/file",digest({})), {})
            for name, pin in (("real/file",digest([])), ("alias/file",digest({}))):
                with self.assertRaises(ValueError):
                    audit._file(d,name,pin)

    def fixture(self):
        f = prior.IncidentTests()
        self.addCleanup(f.doCleanups)
        f.fixture()
        f.out = f.out.resolve()
        parents = {c["source_sha256"]:dict(old=c["group"],block="joined",station="s",others=set(),unplaced=set(),
                   identity=units.canonical(f.links[c["id"]]["irwin"])) for c in f.review["cases"]}
        stub = patch("scripts.fire_second_angles.dependency_index",return_value=(parents,[]))
        stub.start()
        self.addCleanup(stub.stop)
        return f

    def test_original_reproduces_and_new_links_exclude_both_camera_views(self):
        f = self.fixture()
        lock = f.dossier()
        packets = deepcopy(f.rows)
        archived = packets[prior.Z][0]
        key = (units.camera(f.links[prior.Z]["camera"]), units.utc_day(archived["epoch"]))
        added = ({prior.A}, {archived["sha256"]}, {key})
        with patch.object(units, "registry", return_value=prior.FIRES), \
                patch.object(audit, "build", return_value=(added, {})):
            old = units.reviewed(f.out, f.out, lock)
            result = audit.reviewed(f.out, f.out, lock)
            self.assertEqual(old, units.reviewed(f.out, f.out, lock))
        self.assertEqual(result["prior_result_sha256"], digest(old))
        self.assertEqual(result["additional_visible_exclusions"], 2)
        self.assertEqual(result["events"][prior.A]["blockers"], ["dependency_overlap","incident_overlap"])
        self.assertEqual(len(result["events"][prior.A]["cases"]), 2)
        self.assertEqual(result["events"][prior.B]["blockers"],
                         ["camera_day_overlap", "dependency_overlap", "frame_overlap"])
        self.assertEqual(result["status_counts"]["temporal"], {"quarantined": 2})
        self.assertFalse(result["acceptance"] or result["field_evidence"])
        self.assertIsNone(result["independent_fires"])

    def test_previous_exclusion_preserved_and_review_lock_required(self):
        f = self.fixture()
        f.known[0].add(prior.A)
        lock = f.dossier()
        index = f.out / "index.json"
        index.write_text(json.dumps(json.loads(index.read_bytes()), indent=2))
        with patch.object(units, "registry", return_value=prior.FIRES), \
                patch.object(audit, "build", return_value=(f.known, {})):
            result = audit.reviewed(f.out, f.out, lock)
            self.assertEqual(result["additional_visible_exclusions"], 1)
            self.assertEqual(result["events"][prior.B]["blockers"], ["dependency_overlap"])
            self.assertEqual(result["prior_blockers"], {"incident_overlap":1})
            self.assertEqual(result["blockers"], {"incident_overlap":1,"dependency_overlap":2})
            (f.out/"links.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                audit.reviewed(f.out, f.out, lock)

    def test_corrected_fire_cannot_reassign_the_clock_and_still_excludes_other_views(self):
        f = self.fixture()
        f.links[prior.X].update(irwin=prior.B, dispatch="B")
        with patch.object(units, "registry", return_value=prior.FIRES), \
                patch.object(audit, "build", return_value=(f.known, {})):
            result = audit.reviewed(f.out, f.out, f.dossier())
            self.assertEqual(result["unlinked"], [prior.X])
            self.assertEqual(result["conflicting_links"], [prior.X])
            self.assertEqual(result["events"][prior.B]["cases"], [prior.Z])
            self.assertEqual(result["blockers"], {"identity_conflict": 2})
            self.assertEqual(result["status_counts"]["temporal"], {"quarantined": 2})
            f.links[prior.X].update(irwin=prior.C, dispatch="C")
            result = audit.reviewed(f.out, f.out, f.dossier())
            self.assertNotIn(prior.C, result["events"])
            self.assertEqual(result["linked_exclusions"], 3)
            self.assertEqual(result["blockers"], {"identity_conflict": 1, "dependency_overlap": 2})
            f.links[prior.X].update(camera="other-camera")
            with self.assertRaisesRegex(ValueError, "Camera does not match"):
                audit.reviewed(f.out, f.out, f.dossier())

    @skipUnless(os.getenv("GA_FIRE_OPENED_ROOT"), "Needs opened development inventories")
    def test_frozen_development_union(self):
        root = Path(os.environ["GA_FIRE_OPENED_ROOT"])
        known, report = audit.build(root)
        self.assertEqual(list(map(len,known)), [37,11886,154])
        self.assertEqual(list(report["before"].values()), [8,54,8])
        self.assertEqual(list(report["shared"].values()), [0,0,2])
        self.assertEqual(report["inventory"]["exposures"], 11835)
        self.assertEqual(report["inventory"]["hashes_with_multiple_camera_seconds"], 3)
        self.assertEqual(report["inventory"]["seconds_with_multiple_hashes"], 80)
        self.assertEqual(report["new_eligible"], 0)
        self.assertIsNone(report["independent_fires"])
        self.assertTrue(all(a <= b for a,b in zip(units.opened(root),known,strict=True)))
