"""Private offline CITE second readings, without writing any human review archive."""
from hashlib import sha256
from io import BytesIO
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from uuid import uuid4

from PIL import Image

from scripts import fire_cite_blind as blind


class SecondReadings(TestCase):
    def test_pixel_preserving_comment_removal_and_per_read_integrity(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "frame.jpg"
            Image.new("RGB", (1280, 853), "green").save(path, comment=b"private clock")
            raw = path.read_bytes()
            clip = blind.Camera(path.parent, "test", (0,), ((path.name, sha256(raw).hexdigest()),))
            self.assertFalse(clip.allow_model_access)
            self.assertIn(b"private clock", raw)
            output = clip.verified_frame(0)
            self.assertNotIn(b"private clock", output)
            self.assertEqual(output, blind.unmarked(output))
            with Image.open(path) as seen, Image.open(BytesIO(output)) as shown:
                self.assertEqual(seen.tobytes(), shown.tobytes())
            path.write_bytes(output)
            with self.assertRaises(ValueError):
                clip.verified_frame(0)
            with self.assertRaises(ValueError):
                clip.verified_frame(-1)

    def test_only_same_collection_may_reopen(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "collection").write_bytes(b"unrelated")
            (Path(tmp) / "mapping").write_bytes(bytes(32))
            with self.assertRaises(ValueError):
                blind.restore(Path(tmp), Path(tmp))
            self.assertFalse((Path(tmp) / "review.sqlite").exists())

    @skipUnless(getenv("GA_CITE_FINAL"), "Private public-camera archive required")
    def test_full_pack_recovery_and_masking(self):
        root = Path(getenv("GA_CITE_FINAL"))
        archive = blind.load_views(root, bytes(32))
        different = blind.load_views(root, b"x" * 32, verify_bytes=False)
        self.assertTrue(archive.clips.keys().isdisjoint(different.clips))
        self.assertFalse(archive.allow_model_access)
        self.assertEqual(len(archive.clips), 137)
        self.assertEqual(sum(len(c.epochs) for c in archive.clips.values()), 10930)
        with TemporaryDirectory() as tmp:
            state, backup = Path(tmp) / "initial", Path(tmp) / "restored"
            store = blind.provision(state, bytes(32), archive)
            item = store.queue("a")["items"][0]
            self.assertEqual(set(item), {"id", "state"})
            cid = item["id"]
            header = store.get("a", cid)
            self.assertEqual(set(header), {"answer", "id", "times", "version", "state"})
            self.assertEqual(header["times"][0], 0)
            self.assertEqual(header["times"][-1], archive.clips[cid].epochs[-1] - archive.clips[cid].epochs[0])
            answer = dict(frame=0, verdict="pending", first=None, last_clear=None,
                          boxes=[], note="", seen=[0], followup=[])
            request = dict(answer=answer, version=0, submit=False, request_id=uuid4().hex)
            store.delivered("a", cid, 0)
            saved = store.save("a", cid, request)
            self.assertIsNone(store.get("b", cid)["answer"])
            self.assertEqual(store.queue("judge")["total"], 0)
            fresh = blind.server.reopen(state, archive)
            self.assertEqual(saved, fresh.get("a", cid))
            blind.provision(backup, bytes(32), archive, fresh)
            _, reopened, restored = blind.restore(backup, root)
            self.assertEqual(saved, restored.save("a", cid, request))
            self.assertNotEqual(blind.server.credentials(backup), blind.server.credentials(state))
            data = reopened.snapshot(restored)
            self.assertEqual(data["collection"], blind.COLLECTION)
            self.assertIsNone(data["independent_fires"])
            self.assertTrue(data["previously_replayed"])
            self.assertFalse(data["allow_model_access"] or data["acceptance"] or data["field_evidence"])
            self.assertTrue(all(c["answer"] is None and c["decision"] == "pending" for c in data["cases"]))
