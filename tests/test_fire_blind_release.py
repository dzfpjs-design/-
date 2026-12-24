"""No original footage or reviews are accessed in these tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import SkipTest, TestCase
from unittest.mock import patch

try:
    import nacl.public
except ImportError:
    raise SkipTest("Requires the offline PyNaCl package") from None

from scripts import fire_blind_commit as seal, fire_blind_release as release
from scripts.fire_blind_archive import Archive, Clip, HOLDOUT
from scripts.fire_blind_infer import digest, freeze
from scripts.fire_blind_store import Store
from tests.test_fire_blind_compare import prediction, LEFT
from tests.test_fire_blind_store import request


class ReviewSetup:
    shape, binding, archive_type, version = (113, 41), HOLDOUT, Archive, 2

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault, self.custody = base/"vault", base/"custody"
        self.dest, self.db = base/"comparison", base/"records.sqlite"
        seal.prepare(self.vault, self.custody)
        self.public = seal.read(self.vault/"public.key")
        cases = [dict(id=digest(i)[:32], group=digest(i%self.shape[1])[:32], times=[0,20,57,73])
                 for i in range(self.shape[0])]
        cases.sort(key=lambda c:c["id"])
        self.manifest = dict(cases=cases, seal=digest([self.binding,cases]))
        self.archive = self.archive_type(self.manifest, {
            c["id"]: Clip(Path("unused"), digest(c["id"]),
                          tuple(1000+i*200+t for t in c["times"]))
            for i,c in enumerate(cases)
        })
        self.store = Store(self.db, self.manifest)
        seqs = seal.sequences(self.archive)
        recipe = dict(arms=list(seal.infer.ARMS), weights=release.units.WEIGHTS, provider="cpu",
                      thresholds=[.9,.5], sources={"fixture": digest("source")},
                      versions={k:"fixture" for k in "cv2 numpy ort pillow av libav".split()})
        with patch.object(seal.infer, "recipe", return_value=recipe):
            run = freeze(self.vault/"plan.json", seal.plan_for(seqs,self.public,self.binding,self.version))
        for s in seqs:
            rows = [prediction(t, LEFT if i==2 else None) for i,t in enumerate(s.epochs)]
            seal.record(self.vault, s, run, seal.pack(s, run, rows, self.public),self.version)
        sealed = seal.checkpoint(self.vault, seqs, run,self.version)
        self.receipt = freeze(self.vault/"index.json", dict(run=run, packets=sealed))

    def release(self):
        return release.release(self.archive, self.store, self.vault,
                               self.custody, self.receipt, self.dest)

class Boundary(ReviewSetup, TestCase):
    from scripts.fire_boundary_review import SHAPE as shape, BINDING as binding, BoundaryArchive as archive_type
    version = 1

    def test_cross_file_incomplete_rejected_then_review_reopened(self):
        with patch.object(release,"_restore",side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError,"Complete every review"):
                self.release()
            with self.assertRaisesRegex(ValueError,"Different recordings"):
                release.verify(self.vault,Archive(self.manifest,self.archive.clips),self.receipt)
        for key in self.archive.clips:
            for role in ("a","b"):
                for i in range(4):
                    self.store.delivered(role,key,i)
                self.store.save(role,key,request("smoke",boxes=[LEFT]))
        self.store = Store(self.db,self.manifest)
        first = self.release()
        self.assertEqual(first,self.release())
        with self.assertRaisesRegex(ValueError,"Unsupported archive binding"):
            release.units.check_export(self.archive.snapshot(self.store))


class ClosedReview(ReviewSetup, TestCase):
    def test_sealed_verification_and_unfinished_reviews_never_access_custody(self):
        with patch.object(release, "_restore", side_effect=AssertionError), \
             patch.object(seal.infer, "recipe", side_effect=ImportError):
            release.verify(self.vault, self.archive, self.receipt)
            with self.assertRaises(ValueError):
                release.verify(self.vault, self.archive, "0"*64)
            with self.assertRaisesRegex(ValueError, "Complete every review"):
                self.release()
            self.assertFalse(self.dest.exists())
            p = self.vault/"plan.json"
            p.write_bytes(p.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError, "original plan"):
                release.verify(self.vault, self.archive, self.receipt)

    def test_all_cases_required_then_restore_once_across_reopen(self):
        for key in self.archive.clips:
            for role in ("a","b"):
                for i in range(4):
                    self.store.delivered(role,key,i)
                if key == self.manifest["cases"][-1]["id"] and role == "b":
                    with self.assertRaisesRegex(ValueError, "Complete every review"):
                        self.release()
                self.store.save(role,key,request("smoke",boxes=[LEFT]))
        self.store = Store(self.db,self.manifest)
        first = self.release()
        self.assertEqual(self.release(), first)
        scored = json.loads((self.dest/"comparison.json").read_bytes())
        self.assertEqual(scored["commitment"], self.receipt)
        self.assertEqual(digest(scored), first)
        self.assertFalse(scored["acceptance"])
        from scripts.fire_cohort_land import strata
        snap = self.archive.snapshot(self.store)
        cover = dict(cover_year=2021, clips={v.digest:dict(initial={"250":{"10":9}},
                                                          mapped={"250":{"10":10}})
                                           for v in self.archive.clips.values()})
        grouped = strata(cover,review=snap,scored=scored)
        self.assertEqual(grouped["by_cover"]["10"]["all"]["units"],113)
        self.assertEqual(grouped["comparison"],first)
        self.assertIsNone(grouped["independent_fires"])
        self.assertEqual(len(json.loads((self.dest/"index.json").read_bytes())["views"]),113)
        # A sealed snapshot cannot be substituted even after the review.
        p = next(self.vault.glob("*.sealed"))
        b = p.read_bytes()
        p.write_bytes(b[:-1] + bytes([b[-1]^1]))
        with self.assertRaisesRegex(ValueError, "Damaged"):
            self.release()
