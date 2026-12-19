"""Local evaluation guards. No device, notification, or application database connections."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    import numpy as np
    import torch
    from scripts.fire_site_data import H, W, history, stream, stationary, anchored
    from scripts.fire_site_external import unique
    from scripts.fire_site_fit import STEPS, background, commit_epoch, normalize, preference, resume
    from scripts.fire_site_cpu import compare
    from scripts.fire_site_report import ARMS, eligible, decide, match, summary, tally
except ModuleNotFoundError as exc:
    if exc.name not in ("numpy", "torch", "PIL", "cv2"):
        raise
    raise unittest.SkipTest("Visual analysis environment required") from exc


class FixedView(unittest.TestCase):
    def setUp(self):
        self.land = np.random.default_rng(66).integers(0, 255, (H // 2, W // 2), dtype=np.uint8)

    def test_zero_shift_requires_texture_and_both_bands(self):
        frame = self.land
        np.testing.assert_array_equal(stationary(frame, frame.copy()), np.eye(2, 3))
        blank = np.full_like(frame, 128)
        self.assertIsNone(stationary(blank, blank))
        for y in [H // 4, H * 3 // 8]:
            masked = frame.copy()
            masked[y : y + H // 8] = 0
            self.assertIsNone(stationary(masked, frame))
        self.assertIsNone(stationary(frame, np.roll(frame, 1, 1)))
        self.assertIsNone(stationary(frame, frame[::-1].copy()))

    def test_spatial_spread_and_motion_bound(self):
        frame = self.land
        np.testing.assert_array_equal(
            anchored(np.roll(frame, 1, 1), frame), np.array([[1, 0, 2], [0, 1, 0]])
        )
        self.assertIsNone(anchored(np.roll(frame, 10, 0), frame))
        strip = np.zeros_like(frame)
        strip[-80:] = frame[-80:]
        self.assertIsNone(anchored(strip, strip))
        moved = np.roll(frame, 2, 1)
        moved[:160] = np.roll(frame, -2, 1)[:160]
        self.assertIsNone(anchored(moved, frame))

    def test_history_uses_distinct_past_observations(self):
        items = [(s, None, None) for s in (1, 2, 61, 121, 181, 241, 361, 421, 481)]
        self.assertEqual([x[0] for x in history(items, 481)], [421, 181, 61])
        self.assertEqual(history(items, 851), [])

    @patch("scripts.fire_site_data.geometry", return_value=(None, None, None))
    @patch("scripts.fire_site_data.features", return_value=(None, []))
    def test_stream_rejects_cross_view_and_duplicate_times(self, *_):
        rows = [dict(group="A", stamp=i * 60, watch=str(i), size=[800, 600]) for i in range(5)]

        def replay(seq):
            return list(stream(seq, lambda r: b""))

        for fields in (dict(group="B"), dict(stamp=180), dict(watch="0")):
            with self.assertRaises(ValueError):
                replay(rows[:-1] + [dict(rows[-1], **fields)])
        self.assertEqual(replay(rows)[3][0], [120, 60, 0])
        for change in (dict(stamp=331), dict(size=[1200, 800])):
            self.assertEqual(replay(rows[:-1] + [dict(rows[-1], **change)])[-1][0], [])

    def test_duplicate_photos_do_not_fill_time_or_trigger(self):
        def frame(t, key):
            return dict(clock=f"2024-03-07T00:00:{t:02d}", elapsed_s=t, group="X", camera="A", digest=key)

        seq = [frame(0, "a"), frame(7, "a"), frame(14, "b")]
        self.assertEqual([s["elapsed_s"] for s in unique(seq)], [0, 14])
        for end in (frame(19, "a"), frame(30, "c"), dict(frame(20, "d"), elapsed_s=19)):
            with self.assertRaises(ValueError):
                list(unique(seq + [end]))


class PairEvidence(unittest.TestCase):
    def test_no_late_view_as_negatives(self):
        rows = [
            dict(event="fire", stamp=s, t=t, box=None)
            for s, t in [(100, 0), (1200, 0), (200, -1000), (-200, -300), (-300, -400)]
        ]
        self.assertEqual(background(rows, [1, 1, 1, 1, None]), [3])

    def test_single_frame_has_no_temporal_values(self):
        x = torch.randint(0, 256, (3, 5, 6, 8), dtype=torch.uint8)
        other = x.clone()
        other[:, :, :, 4:] = 0
        torch.testing.assert_close(normalize(x, "single"), normalize(other, "single"))
        self.assertFalse(torch.equal(normalize(x, "rank"), normalize(other, "rank")))

    def test_competitor_in_pair_only(self):
        pred = torch.zeros((4, 5, 9, 9))
        label = torch.tensor([[1.0, 0.5, 0.5, 0.1, 0.1]] * 4)
        paired = torch.tensor([True, False])
        neutral = preference(pred, label, paired)
        pred[2, 0, 0, 0] = pred[3, 0, 4, 4] = 10
        self.assertEqual(preference(pred, label, paired), neutral)
        pred[2, 0, 4, 5] = 1
        self.assertGreater(preference(pred, label, paired), neutral)
        pred[0, 0, 4, 4] = 2
        self.assertLess(preference(pred, label, paired), neutral)
        self.assertEqual(preference(pred, label, ~torch.ones_like(paired)), 0.0)

    def test_incomplete_checkpoint_loses_no_verified_epoch(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            state = dict(
                history=[dict(epoch=1)], scheduler={"last_epoch": STEPS}, arm="rank", protocol="pin"
            )
            commit_epoch(path, 1, state)
            (path / "resume-0.pt").write_bytes(b"incomplete")
            self.assertEqual(resume(path, "pin", "rank"), state)
            with self.assertRaises(ValueError):
                resume(path, "pin", "single")
            (path / "resume-1.pt").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                resume(path, "pin", "rank")

    def test_resume_rejects_skipped_epoch_or_wrong_step_count(self):
        for epoch, steps in [(0, STEPS), (1, STEPS - 1)]:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder)
                state = dict(
                    history=[dict(epoch=epoch)], scheduler={"last_epoch": steps}, arm="rank", protocol="pin"
                )
                commit_epoch(path, 1, state)
                with self.assertRaises(ValueError):
                    resume(path, "pin", "rank")


class Evaluation(unittest.TestCase):
    box = [0.3, 0.5, 0.35, 0.56]
    far = [0.4, 0.5, 0.45, 0.56]

    def row(self, *, second=True, ready=True, **fields):
        guess = dict(state="ok", box=self.box, score=0.75) if ready else dict(state="unavailable")
        preds = {arm: guess for arm in ARMS}
        if not second:
            preds["rank"] = dict(guess, box=self.far)
        state = dict(good=True, follow=False, alarm=False, weak=False, cue=None)
        state.update(fields)
        return decide(state, preds, {k: 0.5 for k in ARMS})

    def test_same_decision_at_different_float_precisions(self):
        sample = dict(state="ok", box=self.box, score=0.37)
        alternate = dict(sample, score=0.37000009)
        measured = compare([alternate], [sample], 0.37)
        self.assertEqual(len(measured["raw"]), 1)
        self.assertEqual(measured["guarded"], [])
        self.assertTrue(eligible(0.371, 0.37))
        for value in (float("nan"), float("inf"), -0.1):
            with self.assertRaises(ValueError):
                eligible(value, 0.37)

    def test_reject_different_coverage(self):
        with self.assertRaises(ValueError):
            compare([dict(state="ok")], [dict(state="unavailable")], 0.5)

    def test_no_replacement_or_escalation(self):
        self.assertIsNotNone(self.row()["agreement"]["extra"])
        for state in (
            dict(good=False),
            dict(alarm=True),
            dict(follow=True),
            dict(cue=self.far),
            dict(second=False),
            dict(ready=False),
        ):
            row = self.row(**state)
            self.assertIsNone(row["agreement"]["extra"])
            self.assertEqual(row["agreement"]["total"], state.get("cue"))
            self.assertEqual(row["alarm"], state.get("alarm", False))

    def test_multi_plume_and_unavailable_denominator(self):
        refs = [self.far, self.box]
        self.assertTrue(match(self.box, refs))
        rows = [dict(self.row(ready=b), group="a", boxes=refs) for b in (True, False)]
        report = tally(rows)
        self.assertEqual(report["n"], 2)
        self.assertEqual(report["agreement"]["available"], 1)
        self.assertEqual(report["agreement"]["extra"]["correct"], 1)
        self.assertEqual(report["alarms"], 0)

    def test_include_exact_deadline_without_credit_for_earlier_false_cue(self):
        rows = [dict(self.row(), group="a", stamp=s, digest=str(s)) for s in (10, 370)]
        labels = [
            dict(r, event="one", t=r["stamp"] - 310, box=self.box if r["stamp"] == 370 else None)
            for r in rows
        ]
        result = summary({"valid": rows}, {"valid": labels}, [])["valid"]
        self.assertEqual(result["early"]["n"], 0)
        self.assertEqual(result["inclusive"]["agreement"]["extra"]["correct"], 1)
        self.assertEqual(result["earlier"]["agreement"]["runs"], 1)
        self.assertEqual(result["clean"]["agreement"]["60"], 0)
