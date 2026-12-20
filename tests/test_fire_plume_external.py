"""Development replay accuracy conventions and restart safety."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from scripts import fire_plume_external as run
except ModuleNotFoundError as exc:
    if exc.name not in {"torch", "numpy", "cv2", "PIL", "scipy"}:
        raise
    raise unittest.SkipTest("needs the offline computer vision environment") from exc


BOX = [0.20, 0.40, 0.30, 0.60]


def frame(i):
    return i, None, bytes([i]), [720, 576]


def infer(frames):
    return [dict(box=BOX, score=0.3) for _ in frames]


def mask(smoke):
    gray = np.full((576, 720), 255, np.uint8)
    if smoke:
        gray[288, 180] = 0
    return cv2.imencode(".bmp", gray)[1].tobytes()


class ExternalTests(unittest.TestCase):
    def test_spacing_uses_integer_pts_not_declared_fps(self):
        self.assertEqual(
            list(run.cadence([8, 10, 11, 13, 14, 19], "1/10")),
            [(0, 0.0), (2, 0.3), (4, 0.6), (5, 1.1)],
        )
        self.assertEqual(
            list(run.cadence([3, 4, 5], "1/4")), [(0, 0.0), (1, 0.25), (2, 0.5)]
        )
        for bad in [[], [1, 1], [1, 0], [True, 2]]:
            with self.assertRaises(ValueError):
                list(run.cadence(bad, "1/10"))

    def test_prelocked_limit_and_geometry(self):
        for score, box, want in [
            (run.LIMIT + run.MARGIN, BOX, None),
            (0.19, BOX, BOX),
            (0.9, [0, 0, 1, 1], None),
        ]:
            self.assertEqual(run.candidate(dict(score=score, box=box)), want)
        values = [
            dict(media=t, box=BOX, score=score)
            for t, score in [(0, 0.05), (0.5, 0.19), (0.75, 0.04)]
        ]
        self.assertEqual(
            run.responses(values), dict(samples=3, hints=1, first_media=0.5)
        )

    def test_exact_mask_center_and_no_seconds(self):
        rows = [
            dict(
                frame=n, jpeg=run.checksum(bytes([n])), media=None, score=0.19, box=BOX
            )
            for n in range(3)
        ]
        rows[1]["box"] = [0.1, 0.4, 0.2, 0.6]
        ground = [(n, bytes([n]), mask(n > 0)) for n in range(3)]
        self.assertEqual(
            run.segmentation(rows, ground),
            dict(
                frames=3,
                marked=2,
                first_marked=1,
                hints=3,
                on_unmarked=1,
                located=1,
                first_located=2,
                first_frame_hit=False,
            ),
        )
        with self.assertRaises(ValueError):
            run.segmentation(rows, ground[::-1])
        with self.assertRaises(ValueError):
            run.segmentation(rows, ground[:-1])

    def test_interruption_resumes_only_missing_batch(self):
        with TemporaryDirectory() as tmp, patch.object(run, "BATCH", 2):
            folder = Path(tmp)
            called = []

            def interrupted(frames):
                called.append(frames[0][0])
                if called == [0, 2]:
                    raise RuntimeError("interrupted")
                return infer(frames)

            def start():
                return run.freeze(
                    folder, "policy", [("camera", map(frame, range(3)))], interrupted
                )

            with self.assertRaises(RuntimeError):
                start()
            self.assertFalse((folder / "predictions.json").exists())
            pin = start()
            self.assertEqual(pin, start())
            self.assertEqual(called, [0, 2, 2])
            restored = run.restore_predictions(folder, "policy", pin)
            self.assertEqual([r["frame"] for r in restored["camera"]], [0, 1, 2])
            with self.assertRaises(ValueError):
                run.restore_predictions(folder, "other", pin)
            with self.assertRaises(ValueError):
                run.checkpoint(
                    folder, "camera-000", "policy", [frame(1), frame(0)], infer
                )
            batch = folder / "camera-000.json"
            changed = json.loads(batch.read_bytes())
            changed["body"]["points"][0]["score"] = 0.8
            batch.write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                start()
            with self.assertRaises(ValueError):
                run.restore_predictions(folder, "policy", pin)
