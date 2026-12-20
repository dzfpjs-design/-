"""Clock-strip motion must neither confirm an unchanged scene nor cancel a primary alert."""

from collections import OrderedDict
from datetime import datetime, timezone
from hashlib import sha256
from importlib.util import find_spec
from threading import Lock
from unittest import TestCase, skipUnless
import json

from generic_agents.fire_inference_worker import _score


@skipUnless(find_spec("cv2") and find_spec("numpy"), "Local camera runtime required")
class CameraStrip(TestCase):
    def setUp(self):
        import numpy as np
        from generic_agents.smoke_detector import SmokeDetector

        model = SmokeDetector.__new__(SmokeDetector)
        model._lock = Lock()
        model._history = OrderedDict()
        model.primary = lambda _: (0.91, (0.1, 0.1, 0.2, 0.2))
        model.secondary = lambda _: (0.72, (0.2, 0.1, 0.3, 0.2))
        self.model = model
        self.context = dict(
            scope_id="scope", source_id="one", view_id="fixed", threshold=0.5
        )
        self.scene = np.random.default_rng(81).integers(
            70, 238, (720, 1280, 3), dtype=np.uint8
        )

    def picture(self, second, change=False):
        import cv2

        image = self.scene.copy()
        image[-20:] = 0
        cv2.putText(
            image,
            f"Camera 14  10:15:{second:02d}",
            (12, 716),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.49,
            (255, 255, 255),
            1,
            cv2.LINE_8,
        )
        if change:
            image[675:686, 680:693] = 255
        return image

    def frames(self, seconds, change=False):
        import cv2

        return [
            (
                datetime.fromtimestamp(t, timezone.utc),
                cv2.imencode(".jpg", self.picture(t, change))[1].tobytes(),
            )
            for t in seconds
        ]

    def test_ticking_time_alone_cannot_confirm_a_second_view(self):
        frames = self.frames(range(4))
        self.assertEqual(len({sha256(v).digest() for _, v in frames}), 4)
        rows = _score(self.model, frames, dict(self.context, _check_pairs=True))
        self.assertFalse(rows[0]["pair_aligned"])
        self.assertFalse(rows[2]["pair_aligned"])
        self.assertNotEqual(rows[1]["observation_issue"], "frozen")
        self.assertEqual(rows[2]["observation_issue"], "frozen")
        self.assertTrue(
            all(r["alarm"] and r["smoke_probability"] == 0.91 for r in rows)
        )
        self.assertFalse(self.model._history)

    def test_across_batches_after_interruption_and_new_pixels(self):
        def batch(pictures, n, old=None):
            window = dict(segment="stream", batch=n, history=old or {})
            rows = _score(self.model, pictures, dict(self.context, _segment=window))
            return rows, json.loads(json.dumps(rows[-1]["_next_window"]))

        _, first = batch(self.frames([0, 1]), 0)
        frozen, second = batch(self.frames([2, 3]), 1, first)
        self.assertTrue(
            all(r["observation_issue"] == "frozen" and r["alarm"] for r in frozen)
        )
        resumed, _ = batch(self.frames([4], True), 2, second)
        self.assertNotEqual(resumed[0]["observation_issue"], "frozen")
        reset, _ = batch(self.frames([5]), 1, first)
        self.assertNotEqual(reset[0]["observation_issue"], "frozen")
        separate, _ = batch(self.frames([2]), 4, first)
        self.assertNotEqual(separate[0]["observation_issue"], "frozen")

    def test_single_scene_pixel_change_keeps_frame_distinct(self):
        from generic_agents.smoke_fixed_view import landmarks

        before = self.picture(0)
        later = self.picture(1)
        self.assertEqual(
            landmarks(before)["pixels_sha256"], landmarks(later)["pixels_sha256"]
        )
        later[681, 13, 0] ^= 1
        self.assertNotEqual(
            landmarks(before)["pixels_sha256"], landmarks(later)["pixels_sha256"]
        )

    def test_motion_just_above_strip_away_from_caption_is_visible(self):
        import cv2
        from generic_agents.smoke_fixed_view import landmarks

        for fmt in (".png", ".jpg"):
            before = self.picture(0)
            motion = self.picture(1)
            motion[693:699, 680:693] = 255

            def pixels(image):
                return landmarks(cv2.imdecode(cv2.imencode(fmt, image)[1], 1))[
                    "pixels_sha256"
                ]

            self.assertNotEqual(pixels(before), pixels(motion))

    def test_no_clock_caption_night_and_corner_overlay_use_full_frame(self):
        from generic_agents.smoke_fixed_view import landmarks

        plain = self.scene.copy()
        night = self.picture(4)
        night[-65:-20] = 0
        bar = self.picture(3)
        bar[-20:] = 0
        caption = self.picture(2)
        caption[-18:, -700:] = 113
        for image in (plain, night, bar, caption, plain[:240]):
            self.assertEqual(
                landmarks(image)["pixels_sha256"], sha256(image.tobytes()).digest()
            )

    def test_never_corroborate_a_review_on_a_timestamp_alone(self):
        self.model.primary = lambda _: (0.39, (0.1, 0.1, 0.15, 0.15))
        self.model.secondary = lambda _: (0.01, None)
        rows = _score(self.model, self.frames([0, 1, 2, 3]), self.context)
        self.assertFalse(any(r["alarm"] or r["support_count"] > 1 for r in rows))
        self.assertEqual(rows[-1]["observation_issue"], "frozen")
