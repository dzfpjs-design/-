import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

try:
    from nacl.public import PrivateKey, SealedBox
except ImportError:
    from unittest import SkipTest
    raise SkipTest("Requires the offline PyNaCl package") from None

from scripts import fire_blind_commit as seal
from scripts.fire_blind_infer import digest

def fixture():
    clip = SimpleNamespace(epochs=(19, 78), digest="a"*64)
    return SimpleNamespace(clips={"local": clip})

def rows(seq):
    return [dict(epoch=t, sha256="f"*64, temporal={}, smokeynet=None,
                 yolo11n=dict(score=.125)) for t in seq.epochs]


class Commit(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault, self.custody = base/"vault", base/"custody"
        seal.prepare(self.vault, self.custody)
        self.public = seal.read(self.vault/"public.key")
        self.seq, = seal.sequences(fixture())
        self.run = "e"*64

    def test_private_custody_recovery(self):
        seal.prepare(self.vault, self.custody)
        with self.assertRaises(ValueError):
            seal.prepare(self.vault, self.vault/"inside")
        (self.custody/"private.key").unlink()
        with self.assertRaisesRegex(ValueError, "Recover"):
            seal.prepare(self.vault, self.custody)

    def test_fixed_size_and_incomplete_timelines(self):
        records = rows(self.seq)
        payload = seal.pack(self.seq, self.run, records, self.public)
        self.assertNotIn(b"yolo11n", payload)
        private = PrivateKey(seal.read(self.custody/"private.key"))
        self.assertEqual(json.loads(SealedBox(private).decrypt(payload))["rows"], records)
        records[0]["smokeynet"] = dict(score=.99)
        self.assertEqual(len(payload), len(seal.pack(self.seq, self.run, records, self.public)))
        for broken in (records[::-1], records[1:], [records[0], {"epoch":78}]):
            with self.assertRaises(ValueError):
                seal.pack(self.seq, self.run, broken, self.public)

    def test_resume_restores_index_without_inference_and_rejects_damage(self):
        with patch.object(seal, "load_pack", return_value=fixture()), \
             patch.object(seal.infer, "recipe", return_value={"test":True}), \
             patch.object(seal, "ProcessPoolExecutor", side_effect=AssertionError):
            plan = seal.plan_for([self.seq], self.public)
            run = digest(plan)
            payload = seal.pack(self.seq, run, rows(self.seq), self.public)
            seal.record(self.vault, self.seq, run, payload)
            receipt = seal.commit(None, self.vault, 1)
            self.assertEqual(seal.commit(None, self.vault, 1), receipt)
            p = next(self.vault.glob("*.sealed"))
            blob = p.read_bytes()
            p.write_bytes(blob[:-1]+bytes([blob[-1]^1]))
            with self.assertRaisesRegex(ValueError, "Damaged"):
                seal.commit(None, self.vault, 1)
            p.unlink()
            with self.assertRaisesRegex(ValueError, "Changed"):
                seal.commit(None, self.vault, 1)

    def test_cannot_silently_open_a_different_source(self):
        archive = fixture()
        archive.allow_model_access = False
        with self.assertRaises(ValueError):
            seal.sequences(archive)
        archive.allow_model_access = True
        archive.clips["dup"] = archive.clips["local"]
        with self.assertRaises(ValueError):
            seal.sequences(archive)

    def test_copied_checkpoint_cannot_replace_a_second_clip(self):
        payload = seal.pack(self.seq, self.run, rows(self.seq), self.public)
        seal.record(self.vault, self.seq, self.run, payload)
        other = SimpleNamespace(key="b"*32)
        seal.record(self.vault, other, self.run, payload)
        with self.assertRaisesRegex(ValueError, "Duplicate checkpoint"):
            seal.checkpoint(self.vault, [self.seq, other], self.run)

    def test_misfiled_records_are_rejected_before_index_or_opening(self):
        other = SimpleNamespace(key="b"*32)
        for clip in (self.seq, other):
            payload = seal.pack(self.seq, self.run, rows(self.seq), self.public)
            seal.record(self.vault, clip, self.run, payload)
        p, q = (self.vault / (seq.key+".sealed") for seq in (self.seq, other))
        a, b = p.read_bytes(), q.read_bytes()
        p.write_bytes(b)
        q.write_bytes(a)
        with self.assertRaisesRegex(ValueError, "Damaged checkpoint"):
            seal.checkpoint(self.vault, [self.seq, other], self.run)

    def test_legacy_plan_can_resume_without_rewriting_or_recomputing(self):
        with patch.object(seal, "load_pack", return_value=fixture()), \
             patch.object(seal.infer, "recipe", return_value={"test":True}), \
             patch.object(seal, "ProcessPoolExecutor", side_effect=AssertionError):
            plan = seal.plan_for([self.seq], self.public, version=1)
            run = seal.freeze(self.vault/"plan.json",plan)
            payload = seal.pack(self.seq, run, rows(self.seq), self.public)
            seal.record(self.vault,self.seq,run,payload,version=1)
            original = seal.checkpoint(self.vault,[self.seq],run,version=1)
            self.assertEqual(seal.commit(None,self.vault,1), digest(dict(run=run,packets=original)))
            with self.assertRaises(ValueError):
                seal.checkpoint(self.vault,[self.seq],run,version=2)
