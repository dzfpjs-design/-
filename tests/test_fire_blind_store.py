"""Synthetic review records only. No image, model, live service or holdout dependency."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from uuid import uuid4

from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_store import Error, Store


X, Y, Z = ("1" * 32, "2" * 32, "3" * 32)
MANIFEST = {
    "seal": "0" * 64,
    "cases": [
        {"id": key, "group": group * 32, "times": [0, 20, 57, 73]}
        for key, group in ((X, "a"), (Y, "a"), (Z, "b"))
    ],
}


def archive(manifest=MANIFEST):
    return Archive(manifest, {
        c["id"]: Clip(Path("unused"), c["id"] * 2, tuple(1000 + t for t in c["times"]))
        for c in manifest["cases"]
    })


def request(verdict="clear", *, version=0, submit=True, **changes):
    smoke = verdict == "smoke"
    answer = {
        "frame": 2, "verdict": verdict, "first": 2 if smoke else None,
        "last_clear": 1 if smoke else None, "boxes": [[0, 0, 1, 1]] if smoke else [],
        "note": "", "seen": [0, 1, 2, 3], **changes,
    }
    if smoke and "followup" not in changes and submit and answer["first"] in (0, 1, 2):
        first = answer["first"]
        times = MANIFEST["cases"][0]["times"]
        answer["followup"] = [
            dict(frame=i, verdict="clear", boxes=[])
            for i in range(first + 1, len(times)) if times[i] - times[first] <= 60
        ]
    return {"version": version, "request_id": uuid4().hex, "submit": submit, "answer": answer}


class BlindStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "本地审阅 #1?.db"
        self.store = Store(self.path, MANIFEST)

    def deliver(self, role, key, frames=range(4)):
        for i in frames:
            self.store.delivered(role, key, i)

    def fails(self, status, action, *args):
        with self.assertRaises(Error) as caught:
            action(*args)
        self.assertEqual(caught.exception.status, status)
        self.assertTrue(str(caught.exception))

    def test_resume_last_saved_draft_by_reviewer_after_restart_and_restore(self):
        for role, key in (("a",X), ("a",Y), ("b",Z)):
            self.deliver(role,key)
            self.store.save(role,key,request("pending",submit=False,note="待复核"))
        restored = Store(self.path, MANIFEST)
        self.assertEqual(restored.queue("a")["resume"], Y)
        self.assertEqual(restored.queue("b")["resume"], Z)
        self.assertNotIn("resume", restored.queue("judge"))
        self.assertEqual([x["id"] for x in restored.queue("a")["items"]], [X,Y,Z])
        restored.save("a", X, request("pending", version=1, submit=False,note="稍后核对"))
        restored.backup(self.path.parent / "restore.db")
        backup = Store(self.path.parent / "restore.db", MANIFEST)
        self.assertEqual(backup.queue("a")["resume"], X)
        backup.save("a", X, request(version=2))
        self.assertEqual(backup.queue("a")["resume"], Y)
        backup.save("a", Y, request(version=1))
        self.assertNotIn("resume", backup.queue("a"))
        self.assertEqual(backup.queue("b")["resume"], Z)

    def test_followup_tracks_actual_times_and_requires_a_decision_per_frame(self):
        manifest = deepcopy(MANIFEST)
        manifest["cases"][0]["times"] = [0, 30, 34, 90, 91, 121]
        store = Store(self.path.with_name("window.db"), manifest)
        for i in range(6):
            store.delivered("a", X, i)
        packet = request("smoke", first=1, last_clear=0, seen=list(range(6)))
        answer = packet["answer"]
        answer.pop("followup", None)
        self.fails(422, store.save, "a", X, packet)
        def part(i, verdict="clear", boxes=None):
            return dict(frame=i, verdict=verdict, boxes=[] if boxes is None else boxes)
        for records in [
            [part(2)], [part(2),part(4)], [part(2),part(3),part(4)],
            [part(2),part(3,"pending")], [part(2),part(3,"smoke")],
            [part(2),part(3,"clear",[[0,0,1,1]])], [part(2),part(2)],
            [part(3),part(2)], [part(1),part(3)], [part(True),part(3)],
            [part(2),part(3,"smoke",[[0,0,1,True]])], [part(2),{**part(3),"guess":1}],
        ]:
            answer["followup"] = records
            self.fails(422, store.save,"a",X,packet)
        answer["followup"]=[part(2,"uncertain"),part(3,"smoke",[[.1,.2,.3,.4]])]
        answer["seen"]=[0,1,2,4,5]
        self.fails(422,store.save,"a",X,packet)
        answer["seen"]=[0,1,2,3]
        final = store.save("a",X,packet)
        self.assertEqual(final["answer"],answer)
        self.assertEqual(store.save("a",X,packet),final)
        pack = archive(manifest)
        self.assertEqual(pack.snapshot(store)["cases"][0]["first_minute"], [])
        for i in range(4):
            store.delivered("b", X, i)
        store.save("b", X, {**packet, "request_id": uuid4().hex})
        case = pack.snapshot(store)["cases"][0]
        self.assertEqual(case["first_minute"], [
            dict(frame=1, epoch=1030, elapsed=0, verdict="smoke", boxes=[[0, 0, 1, 1]]),
            dict(frame=2, epoch=1034, elapsed=4, verdict="uncertain", boxes=[]),
            dict(frame=3, epoch=1090, elapsed=60, verdict="smoke", boxes=[[.1, .2, .3, .4]]),
        ])
        self.assertEqual((case["gap_seconds"], case["last_clear_epoch"]), (30, 1000))

    def test_old_locked_submissions_retry_without_inventing_later_smoke(self):
        # Reproduce the prior on-disk schema and a client that missed the save response.
        payload = request("smoke", seen=[0, 1, 2])
        del payload["answer"]["followup"]
        original = json.dumps(payload["answer"], sort_keys=True, separators=(",", ":"))
        for role in ("a", "b"):
            self.deliver(role, X, range(3))
            payload["request_id"] = uuid4().hex
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "INSERT INTO revisions(role,case_id,version,request_id,submitted,answer)"
                    " VALUES (?,?,1,?,1,?)", (role, X, payload["request_id"], original),
                )
        reopened = Store(self.path, MANIFEST)
        before = archive().snapshot(reopened)
        case = before["cases"][0]
        self.assertEqual(case["decision"], "agreement")
        self.assertEqual(case["first_minute"][-1], dict(
            frame=3, epoch=1073, elapsed=16, verdict="missing", boxes=[],
        ))
        self.assertEqual(reopened.save("b", X, payload)["answer"], payload["answer"])
        changed = deepcopy(payload)
        changed["answer"]["note"] = "修改"
        self.fails(409, reopened.save, "b", X, changed)
        self.deliver("b", Y)
        self.fails(422, reopened.save, "b", Y, {**payload, "request_id": uuid4().hex})
        self.assertEqual(archive().snapshot(Store(self.path, MANIFEST)), before)

    def test_snapshot_verifies_manifest_even_if_seal_reused(self):
        for name, value in (("group", Z), ("times", [0, 21, 57, 73]), ("id", Z)):
            manifest = deepcopy(MANIFEST)
            manifest["cases"][0][name] = value
            with self.assertRaises(ValueError):
                Archive(manifest, archive().clips).snapshot(self.store)

    def test_disagreement_on_followup_only_goes_to_judge_and_survives_backup(self):
        for actor in ("a","b","judge"):
            self.deliver(actor,X)
            if actor=="a":
                draft=request("smoke",submit=False,followup=[dict(frame=3,verdict="pending",boxes=[])])
                self.store.save("a",X,draft)
                self.assertEqual(Store(self.path,MANIFEST).get("a",X)["answer"], draft["answer"])
                self.assertIsNone(self.store.get("b",X)["answer"])
            boxes = [[0,.1,.2,.3]] if actor=="a" else [[.6,.1,.8,.3]]
            packet=request("smoke",version=int(actor=="a"),followup=[dict(frame=3,verdict="smoke",boxes=boxes)])
            self.store.save(actor,X,packet)
            if actor=="b":
                exp=self.store.export()["cases"][0]
                self.assertEqual((exp["decision"],exp["answer"]),("conflict",None))
                self.assertEqual(len(self.store.get("judge",X)["opinions"]),2)
        backup=self.path.with_name("restored.db")
        self.store.backup(backup)
        out=Store(backup,MANIFEST).export()["cases"][0]
        self.assertEqual((out["decision"],out["answer"]),("adjudicated",packet["answer"]))
        reviewed = archive().snapshot(Store(backup, MANIFEST))["cases"][0]
        self.assertEqual(reviewed["first_minute"][-1]["boxes"], [[.6, .1, .8, .3]])

    def test_isolated_roles_groups_and_adjudication(self):
        store = self.store
        queue_b = store.queue("b")
        visible = store.get("b", X)
        self.assertEqual(set(visible), {"id", "state", "times", "version", "answer"})
        self.assertEqual(visible["state"], "new")
        self.fails(403, store.queue, None)
        self.fails(403, store.save, "observer", X, request())
        self.fails(404, store.get, "b", "f" * 32)
        self.deliver("a", X)
        first = store.save("a", X, request("smoke", note="第一人"))
        self.assertEqual(store.queue("b"), queue_b)
        self.assertEqual(store.get("b", X), visible)
        self.assertEqual(store.get("a", Y)["state"], "new")
        self.deliver("b", X)
        store.save("b", X, request(submit=False))
        self.assertEqual(store.queue("judge")["total"], 0)
        self.fails(404, store.get, "judge", X)
        self.fails(404, store.save, "judge", X, request())
        self.assertIsNone(store.export()["cases"][0]["answer"])
        second = store.save("b", X, request(version=1))
        self.assertEqual(store.get("a", X), first)
        self.assertEqual(store.queue("judge")["items"], [{"id": X, "state": "new"}])
        self.assertEqual(store.get("judge", X)["opinions"], [first["answer"], second["answer"]])
        self.fails(404, store.get, "judge", Y)
        self.fails(404, store.save, "judge", Y, request())
        self.fails(422, store.save, "judge", X, request("uncertain"))
        self.deliver("judge", X)
        store.save("judge", X, request("uncertain", submit=False))
        case = store.export()["cases"][0]
        self.assertEqual(case["decision"], "conflict")
        self.assertIsNone(case["answer"])
        final = store.save("judge", X, request("uncertain", version=1))
        self.fails(409, store.save, "judge", X, request(version=2))
        self.assertEqual(store.queue("judge")["done"], 1)
        self.assertEqual(store.get("b", X), second)
        data = store.export()
        case = data["cases"][0]
        self.assertEqual(case["answer"], final["answer"])
        self.assertEqual(case["decision"], "adjudicated")
        self.assertEqual(case["group"], data["cases"][1]["group"])
        self.assertEqual(set(case["reviews"]), {"a", "b", "judge"})
        for item in [data, *data["cases"]]:
            self.assertIs(item["field_evidence"], False)
            self.assertIs(item["acceptance"], False)
        self.assertIsNone(data["cases"][1]["answer"])

    def test_agreement_requires_distinct_matches_and_matching_frame_times(self):
        store = self.store
        for key in (X, Y, Z):
            for actor in ("a", "b"):
                self.deliver(actor, key)
        # First box matches either, but the second one matches only the first.
        a = request("smoke", seen=[0, 1, 2, 3], boxes=[[0, 0, .8, 1], [0, 0, .4, 1]])
        b = request("smoke", boxes=[[0, 0, .6, 1], [.3, 0, .8, 1]], frame=3, note="已核对")
        store.save("a", X, a)
        store.save("b", X, b)
        store.save("a", Y, request("smoke", boxes=[[0, 0, .5, 1], [0, 0, .4, 1]]))
        store.save("b", Y, request("smoke", boxes=[[0, 0, .5, 1], [.6, 0, 1, 1]]))
        store.save("a", Z, request("smoke"))
        store.save("b", Z, request("smoke", last_clear=None))
        x, y, z = store.export()["cases"]
        self.assertEqual(x["decision"], "agreement")
        self.assertEqual(x["answer"], a["answer"])
        self.assertEqual(x["reviews"]["b"]["answer"], b["answer"])
        self.assertEqual([y["decision"], z["decision"]], ["conflict", "conflict"])
        self.fails(404, store.get, "judge", X)
        self.assertEqual(store.queue("judge")["total"], 2)

    def test_agreement_at_threshold_and_uncertain(self):
        for key, verdict in ((X, "smoke"), (Y, "clear"), (Z, "uncertain")):
            self.deliver("a", key)
            self.deliver("b", key)
            a, b = request(verdict), request(verdict)
            if key == X:
                b["answer"]["boxes"] = [[0, 0, .5, 1]]
            self.store.save("a", key, a)
            self.store.save("b", key, b)
        self.assertEqual(self.store.queue("judge")["total"], 0)
        self.assertEqual([c["answer"]["verdict"] for c in self.store.export()["cases"]],
                         ["smoke", "clear", "uncertain"])

    def test_restart_and_backup_keep_versions_and_retries(self):
        self.deliver("a", X)
        draft = request("pending", submit=False, note="草稿", seen=[0])
        state = self.store.save("a", X, draft)
        restored = Store(self.path, MANIFEST)
        self.assertEqual(restored.get("a", X), state)
        self.assertEqual(restored.save("a", X, draft), state)
        self.fails(409, restored.save, "a", X, request())
        self.fails(409, restored.save, "a", Y, draft)
        self.fails(409, restored.save, "b", X, draft)
        self.fails(409, restored.save, "a", X, {**draft, "answer": request()["answer"]})
        backup = self.path.with_name("backup.db")
        restored.backup(backup)
        before = restored.export()
        final = restored.save("a", X, request("smoke", version=1))
        self.fails(409, restored.save, "a", X, draft)
        self.assertEqual(restored.get("a", X), final)
        self.fails(409, restored.save, "a", X, request(version=2))
        self.fails(409, restored.backup, backup)
        self.fails(409, restored.backup, self.path)
        copy = Store(backup, MANIFEST)
        self.assertEqual(copy.export(), before)
        self.assertEqual(copy.save("a", X, draft), state)
        copy.save("a", X, request(version=1))
        self.assertEqual(restored.get("a", X), final)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_save_survives_abrupt_process_exit(self):
        code = """
import json, os, sys
from scripts.fire_blind_store import Store
path, manifest, case, payload = json.loads(sys.stdin.read())
Store(path, manifest).save('a', case, payload)
os._exit(0)
"""
        self.deliver("a", X)
        data = request("smoke", submit=False, first=None, boxes=[])
        subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parents[1],
                       input=json.dumps([str(self.path), MANIFEST, X, data]), text=True, check=True)
        self.assertEqual(self.store.get("a", X)["answer"], data["answer"])
        self.assertEqual(self.store.save("a", X, data)["version"], 1)

    def test_concurrent_saves_retry_and_stale_pages(self):
        def simultaneous(key, inputs):
            barrier = Barrier(len(inputs))

            def save(data):
                barrier.wait(timeout=5)
                try:
                    return self.store.save("a", key, data)["version"]
                except Error as exc:
                    return exc.status

            with ThreadPoolExecutor(max_workers=len(inputs)) as pool:
                return sorted(pool.map(save, inputs))

        self.deliver("a", X)
        self.deliver("a", Y)
        self.assertEqual(simultaneous(X, [request(submit=False)] * 4), [1] * 4)
        self.assertEqual(simultaneous(Y, [request(submit=False) for _ in range(4)]), [1, 409, 409, 409])
        self.assertEqual(self.store.get("a", Y)["version"], 1)

    def test_reject_invalid_fields_without_leaving_partial_state(self):
        self.deliver("a", X)
        box = [0, 0, 1, 1]
        bad = [
            {}, {**request(), "version": True}, {**request(), "request_id": "x"},
            {**request(), "submit": 1}, {**request(), "case_id": Y},
            request("pending"), request("smoke", boxes=[]), request("smoke", first=None),
            request("smoke", last_clear=2), request("clear", first=0),
            request("uncertain", boxes=[box]), request("clear", last_clear=0),
        ]
        for changes in [
            {"note": "中" * 501}, {"note": None}, {"first": 4}, {"last_clear": -1},
            {"first": True}, {"frame": 2.0}, {"frame": None}, {"boxes": [box] * 9},
            {"boxes": [[0, 0, False, 1]]}, {"boxes": [[0, 0, 2, 1]]},
            {"boxes": [[0, 0, float("nan"), 1]]}, {"boxes": [[0, 0, 0, 1]]},
            {"boxes": [[0, 0, 1]]}, {"extra": True},
        ]:
            bad.append(request("smoke", submit=False, **changes))
        for payload in bad:
            self.fails(422, self.store.save, "a", X, payload)
        self.assertEqual(self.store.get("a", X)["version"], 0)
        self.store.save("a", X, request("smoke", first=0, last_clear=None, note="中" * 500))

    def test_seen_requires_delivery_and_acknowledgement_for_this_role_and_case(self):
        store = self.store
        self.fails(403, store.delivered, "other", X, 0)
        self.fails(404, store.delivered, "judge", X, 0)
        self.fails(404, store.delivered, "a", "f" * 32, 0)
        for bad in (True, 1.0, -1, 4, "1"):
            self.fails(422, store.delivered, "a", X, bad)
        self.deliver("a", X, [0, 0, 2, 3])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delivered").fetchone()[0], 3)
        self.deliver("a", Y)
        self.deliver("b", X)
        self.fails(422, store.save, "a", X, request("smoke", seen=[0, 1, 2]))
        self.deliver("a", X, [1])
        for seen in (None, [True], [1.0], [4], [-1], [0, 0], [2, 0], "1"):
            self.fails(422, store.save, "a", X, request(submit=False, seen=seen))
        missing = request(submit=False)
        del missing["answer"]["seen"]
        self.fails(422, store.save, "a", X, missing)
        self.fails(422, store.save, "a", X, request("smoke", seen=[0, 2, 3]))
        for verdict in ("clear", "uncertain"):
            self.fails(422, store.save, "a", X, request(verdict, seen=[0, 1, 2]))
        draft = request("pending", submit=False, seen=[0, 2])
        store.save("a", X, draft)
        store = Store(self.path, MANIFEST)
        self.assertEqual(store.get("a", X)["answer"]["seen"], [0, 2])
        rollback = request("pending", submit=False, seen=[0, 1], version=1)
        self.fails(409, store.save, "a", X, rollback)
        final = store.save("a", X, request("smoke", seen=[0, 1, 2, 3], version=1))
        self.fails(409, store.save, "a", X, draft)
        self.assertEqual(store.get("a", X), final)

    def test_only_empty_matching_legacy_archive_is_upgraded(self):
        def remove_table(table):
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("DROP TABLE " + table)

        remove_table("delivered")
        old = self.path.read_bytes()
        self.fails(409, Store, self.path, {**MANIFEST, "seal": "1" * 64})
        self.assertEqual(old, self.path.read_bytes())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE unrelated(id TEXT)")
        other = self.path.read_bytes()
        self.fails(409, Store, self.path, MANIFEST)
        self.assertEqual(other, self.path.read_bytes())
        remove_table("unrelated")
        self.store = Store(self.path, MANIFEST)
        self.deliver("a", X)
        self.store.save("a", X, request("smoke"))
        remove_table("delivered")
        populated = self.path.read_bytes()
        self.fails(409, Store, self.path, MANIFEST)
        self.assertEqual(populated, self.path.read_bytes())

    def test_manifest_and_unrelated_files_protected(self):
        for times in ([], [1], [0, 0], [0, False], [0, 2, 1]):
            bad = deepcopy(MANIFEST)
            bad["cases"][0]["times"] = times
            self.fails(422, Store, self.path, bad)
        edited = deepcopy(MANIFEST)
        edited["cases"][0]["group"] = "d" * 32
        self.fails(409, Store, self.path, edited)
        self.fails(409, Store, self.path, {**MANIFEST, "seal": "1" * 64})
        other = self.path.with_name("other.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE different (note TEXT)")
        conn.close()
        original = other.read_bytes()
        self.fails(409, Store, other, MANIFEST)
        self.fails(409, self.store.backup, other)
        other.replace(self.path)
        self.fails(409, self.store.save, "a", X, request())
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
