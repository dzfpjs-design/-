"""Regression checks for paired causal proposals on open, archived smoke sequences."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from scripts import fire_plume_original as trial
    from scripts import fire_plume_original_assess as audit
    from scripts import fire_plume_short_history as short
    from scripts import fire_plume_stream_pair as stream
    from scripts import fire_plume_change_point as change
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs the offline computer vision environment") from exc

BOX = [0.25, 0.25, 0.35, 0.35]
OTHER = [0.4, 0.1, 0.5, 0.2]


def scene(**extra):
    return dict(
        dict(
            group="cam",
            stamp=10,
            current=None,
            alarm=False,
            follow=False,
            good=True,
            photo=dict(ready=True),
            boxes=[BOX],
            event="event",
        ),
        **extra,
    )


def prediction(score):
    return dict(score=score, box=BOX)


class OriginalTest(unittest.TestCase):
    def test_same_geometry_and_restored_translation(self):
        raw = np.random.default_rng(29).integers(0, 256, (720, 1080, 3), dtype=np.uint8)
        payload = cv2.imencode(".jpg", raw)[1].tobytes()
        watch = trial.site.geometry(payload, [1080, 720])
        pixels = trial.resize(trial.decode(payload, [1080, 720]), 1)
        np.testing.assert_array_equal(watch[0], pixels[0])
        np.testing.assert_array_equal(watch[2], pixels[1])
        shift = np.array([[1, 0, 0.5], [0, 1, -1]], dtype=np.float32)
        with patch.object(trial.site, "align_map", return_value=shift):
            expected, _ = trial.site.features(watch, [watch[:2]] * 3)
        actual = trial.features(pixels, [pixels[0]] * 3, [shift] * 3, 1)
        np.testing.assert_array_equal(actual, expected)
        with self.assertRaises(ValueError):
            trial.decode(payload, [720, 1080])

    def test_double_resolution_changes_translation_only(self):
        y = np.zeros((1280, 1920), np.uint8)
        y[210:233, 310:340] = 255
        shift = np.array([[1, 0, 1.5], [0, 1, -2]], dtype=np.float32)
        now = cv2.warpAffine(
            y, np.array([[1, 0, 3], [0, 1, -4]], dtype=np.float32), (1920, 1280)
        )
        found = trial.features((now, now), [y] * 3, [shift] * 3, 2)
        self.assertTrue(np.all(found[:, :, 4:] == 128))
        self.assertEqual(shift[:, 2].tolist(), [1.5, -2.0])

    def test_invalid_inputs_cannot_change_study_groups(self):
        with self.assertRaises(ValueError):
            trial.originals(None, None, "holdout", [])
        a = [dict(state="ok"), dict(state="alignment")]
        predictions = {k: prediction(0.25) for k in trial.ARMS}
        trial.validate(a, [predictions, None])
        for bad in (
            [predictions],
            [predictions, predictions],
            [dict(watch=prediction(0.25)), None],
            [dict(predictions, watch=prediction(float("nan"))), None],
        ):
            with self.assertRaises(ValueError):
                trial.validate(a, bad)

    def test_input_identity_and_cutoff_arm(self):
        row = scene()
        cuts = dict.fromkeys(trial.ARMS, 0.2)
        cuts["watch"] = 0.4
        data = dict.fromkeys(trial.ARMS, prediction(0.3))
        info = dict(stamp=10, group="cam", state="ok")
        audit.attach([row], [info], [data], cuts)
        self.assertEqual(row["original"]["extra"], BOX)
        self.assertIsNone(row["original_same"]["extra"])
        self.assertIsNone(row["watch"]["extra"])
        result = audit.inspect([row])
        self.assertEqual(result["watch"]["score_rejected"], 1)
        self.assertEqual(result["original"]["located_events"], ["event"])
        for bad in (
            dict(info, group="other"),
            dict(info, state="history"),
            dict(info, stamp=11),
        ):
            with self.assertRaises(ValueError):
                audit.attach([scene()], [bad], [data], cuts)

    def test_cannot_replace_existing_work_or_reject_a_live_cue(self):
        for attr in (
            {"good": False},
            {"alarm": True},
            {"follow": True},
            {"current": OTHER},
        ):
            result = audit.decision(scene(**attr), prediction(0.91), 0.2)
            self.assertIsNone(result["extra"])
            self.assertEqual(result["total"], attr.get("current"))
        self.assertFalse(audit.decision(scene(current=OTHER), None, 0.2)["ready"])
        self.assertIsNone(audit.decision(scene(), prediction(0.200001), 0.2)["total"])

    def test_checkpoint_rejects_damage_reorder_or_policy_change(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            raw = d / "0.json"
            pin = trial.seal(raw, dict(key="known", start=0, predictions=[None]))
            rows = [dict(state="history")]
            self.assertEqual(trial.block(d, 0, "known", rows, pin), [None])
            with self.assertRaises(ValueError):
                trial.block(d, 0, "other", rows, pin)
            raw.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                trial.block(d, 0, "known", rows, pin)


def frames(values):
    return [(i, i * 0.25, bytes([v]), [64, 48]) for i, v in enumerate(values)]


def pair(i, t, score=0.35):
    return dict(frame=i, jpeg=f"{i:064x}", media=t, score=0.8, box=BOX), dict(
        frame=i,
        jpeg=f"{i:064x}",
        primary=score,
        box=BOX,
        secondary=0.3,
        secondary_box=BOX,
    )


class OrderedTest(unittest.TestCase):
    def test_no_future_and_no_borrowed_initial_history(self):
        photos = frames(range(12))
        rows = list(short.history(photos))
        self.assertEqual(rows[:5], list(short.history(photos[:5])))
        self.assertEqual(rows[3]["prior"], [2, 1, 0])
        self.assertEqual(rows[11]["prior"], [10, 6, 3])
        missing = [(i, None, raw, size) for i, _, raw, size in photos]
        self.assertTrue(all(r["media"] is None for r in short.history(missing)))
        for bad in (
            [missing[0], missing[2]],
            [missing[0], photos[1]],
            [photos[1], photos[0]],
        ):
            with self.assertRaises(ValueError):
                list(short.history(bad))

    def test_no_repetition_or_gap_used_as_evidence(self):
        shots = frames([1, 1, 3, 4, 5])
        result = list(short.history(shots))
        self.assertEqual(result[1]["state"], "repeat")
        self.assertEqual(result[4]["prior"], [3, 2, 0])
        for frame in [(5, 4.0, b"x", [64, 48]), (5, 1.25, b"x", [64, 47])]:
            self.assertEqual(
                list(short.history([*shots, frame]))[-1]["state"], "history"
            )
        with self.assertRaises(ValueError):
            short.validate(result[1], dict(state="ok", point=prediction(0.9)))

    def test_exact_jpeg_required_even_when_pts_match(self):
        img, score = pair(7, 0.0)
        old = dict(score, jpeg="f" * 64)
        self.assertEqual(stream.pair([img], [old], [score]), [(img, score)])
        for replacements in ([], [old], [score, score], [dict(score, frame=8)]):
            with self.assertRaises(ValueError):
                stream.pair([img], [old], replacements)

    def test_only_prior_same_location_supports_single_image(self):
        first = pair(1, 0)
        end = pair(2, 2)
        result = stream.characterize("clip", [first, end])
        self.assertEqual(result["repeated"], dict(count=1, first=2))
        self.assertEqual(result["primary"]["count"], 0)
        for a, b in (
            (dict(end[0], media=1.99), end[1]),
            (dict(end[0], box=OTHER), end[1]),
            (dict(end[0], jpeg=first[0]["jpeg"]), end[1]),
        ):
            self.assertEqual(
                stream.characterize("clip", [first, (a, b)])["repeated"]["count"], 0
            )
        self.assertEqual(
            stream.characterize("clip", [pair(1, 0, 0.5)])["primary"]["count"], 1
        )

    def test_change_localizes_bright_spot_and_removes_global_light(self):
        old = np.full((640, 960), 90, np.uint8)
        now = old + 30
        self.assertEqual(change.point(now, [old] * 3)["score"], 0)
        now[100:128, 320:348] += 50
        point = change.point(now, [old] * 3)
        self.assertTrue(320 < point["x"] * 960 < 348 and 100 < point["y"] * 640 < 128)
        self.assertGreater(point["score"], 0)
        self.assertEqual(change.point(now, [now] * 3)["score"], 0)
        with self.assertRaises(ValueError):
            change.point(now, [old] * 2)

    def test_unavailable_is_retained_and_a_point_is_not_a_box(self):
        row = dict(event="event", box=[0.25, 0.25, 0.6, 0.6])
        sample = dict(x=0.4, y=0.4, score=0.45)
        stat = change.window([(row, sample), (row, None)], 0.45)
        self.assertEqual(
            [stat[k] for k in ("available", "marked", "raw", "located", "events")],
            [1, 2, 1, 0, 0],
        )
        self.assertEqual(change.window([(row, dict(sample, x=0.6))], 0.3)["raw"], 0)


if __name__ == "__main__":
    unittest.main()
