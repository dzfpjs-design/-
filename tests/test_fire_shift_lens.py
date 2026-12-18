"""Replay integrity and summary checks without running any detector or verifier."""
import os
from importlib.util import find_spec
from pathlib import Path
from unittest import TestCase, skipUnless

ML = all(find_spec(x) is not None for x in ("torch", "cv2", "numpy", "PIL"))
if ML:
    from scripts import fire_shift_lens as shift, fire_shift_verify as verify

COUNTS = "06f08e6388b89c9597525996d018482ebf3dd4154605163fb9de42432fef82de"


def camera(group):
    frames = [dict(group=group, site=group, stamp=t, digest=f"{group}-{t}", size=[1280, 720])
              for t in (0, 150, 270, 330)]
    answers = [dict(key=f["digest"], refs=[], status="history", change=None, coarse=None, fine=None)
               for f in frames]
    answers[-1].update(status="ok", refs=[f["digest"] for f in frames[-2::-1]])
    return frames, answers


@skipUnless(ML, "Offline vision environment required")
class TestShiftLens(TestCase):
    def test_prediction_order_and_baseline_must_both_match(self):
        frames, answers = camera("a")
        base = [dict(key=f["digest"], base=None) for f in frames]
        verify.align(frames, base, answers)
        for broken in (answers[:-1], answers+[answers[-1]], answers[::-1], [answers[1]]+answers[1:]):
            with self.assertRaises(ValueError):
                shift.check(frames, broken)
        for broken in (base[:-1], base[::-1], base+[base[-1]]):
            with self.assertRaises(ValueError):
                verify.align(frames, broken, answers)

    def test_cross_camera_context_and_missing_history_band_are_rejected(self):
        a, x = camera("a")
        b, y = camera("b")
        shift.check(a+b, x+y)
        for ref in range(3):
            refs = y[-1]["refs"].copy()
            refs[ref] = x[-1]["refs"][ref]
            with self.assertRaisesRegex(ValueError, "context"):
                shift.check(a+b, x+y[:-1]+[dict(y[-1], refs=refs)])
        shortened = [a[0], a[2], a[3]]
        with self.assertRaisesRegex(ValueError, "context"):
            shift.check(shortened, [x[0], x[2], x[3]])
        cold = dict(x[-1], status="history", refs=[])
        shift.check(shortened, [x[0], x[2], cold])
        for bad in (dict(cold, status="ok"), dict(cold, fine=[1])):
            with self.assertRaises(ValueError):
                shift.check(shortened, [x[0], x[2], bad])

    def test_response_separates_cameras_and_preserves_baseline(self):
        rows = []
        for group, t in (("a", 0), ("a", 300), ("a", 601), ("b", 601)):
            row = dict.fromkeys(verify.results.POLICIES)
            row.update(group=group, stamp=t, lens=dict(status="ok"), paired=[1], base=[1] if not t else None)
            rows.append(row)
        out = verify.response(rows)
        self.assertEqual(out["paired"], dict(frames=4, timestamps=[0, 300, 601, 601], count=3,
                                             extra_episodes=2, longest_seconds=300))
        self.assertIsNone(out["verified"]["longest_seconds"])
        frames, answers = camera("a")
        mark = [.1, .2, .3, .4]
        base = [dict(key=f["digest"], base=mark) for f in frames]
        for row in verify.align(frames, base, answers):
            self.assertTrue(all(row[m] == mark for m in ("paired", "strict", "contrast")))

    @skipUnless(os.environ.get("GA_FIRE_RESEARCH"), "Private camera archive required")
    def test_sealed_six_view_summary_from_original_scores(self):
        root = Path(os.environ["GA_FIRE_RESEARCH"])
        path = root/shift.HOME
        cache = path/"核验"
        counts = verify.read(path/"counts.json", COUNTS)
        plan = verify.read(cache/"plan.json", counts["plan"])
        self.assertEqual(counts["model"], verify.verify.MODEL)
        self.assertEqual(plan["series"], [verify.file_sha(path/p/"observed.json") for p in shift.PARTS])
        self.assertEqual(verify.file_sha(path/"scores.json"), counts["scores"])
        scores = verify.lens.scan.read_packet(path/"scores.json", counts["plan"])
        prior = verify.read(root/"季节值守/对照汇总.json", verify.gallery.PROOF)
        views, keys = {}, []
        for part in shift.PARTS:
            rows, jobs = verify.prepare(root, part, cache, prior)
            views[part] = rows
            keys.extend(job[3]["key"] for job in jobs)
        self.assertEqual(keys, [s["key"] for s in scores])
        self.assertEqual(verify.fingerprint(verify.serialize(keys)), plan["keys"])
        verify.results.combined([row for batch in views.values() for row in batch],
                                counts["threshold"], {s["key"]: s for s in scores})
        self.assertEqual({part: verify.response(rows) for part, rows in views.items()}, counts["views"])
