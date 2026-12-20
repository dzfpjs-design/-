"""Synthetic, timestamped frames for the offline queue; no dataset access."""

from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    import numpy as np
    from scripts import fire_revisit_queue as rq
except ModuleNotFoundError as exc:
    if exc.name not in ("cv2", "numpy", "PIL"):
        raise
    raise unittest.SkipTest("requires the smoke image environment") from exc


A = (0.1, 0.1, 0.3, 0.3)
B = (0.14, 0.1, 0.34, 0.3)
C = (0.7, 0.7, 0.9, 0.9)


class RevisitQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = np.random.default_rng(921).integers(0, 256, (360, 640, 3), np.uint8)

    def image(
        self,
        t,
        box=A,
        *,
        score=0.3,
        frame=None,
        view="lens",
        source="camera",
        scope="s",
        shift=0,
    ):
        pixels = np.roll(self.scene, shift, axis=1)
        marker = t if frame is None else frame
        pixels[20:40, 20:50, :] = int(100 * marker) % 251
        obs = rq.prior.SmokeFrame(
            scope,
            source,
            view,
            sha256(pixels).hexdigest(),
            rq.prior.EPOCH + timedelta(seconds=t),
            score,
            box,
        )
        return rq.prior.fixed.camera_view(obs, pixels)

    def test_hold_first_frame_and_no_repeated_review(self):
        old = rq.Queue("s", "camera", "rolling")
        new = rq.Queue("s", "camera")
        for k in range(9):
            image = self.image(k / 4, A if k < 8 else B)
            previous = old.push(image, True)
            current = new.push(image, True)
            self.assertEqual(previous["request"], "opened")
            if 0 < k < 8:
                self.assertEqual(current["request"], "joined")
                self.assertEqual(rq.stamp(new.anchor), rq.prior.EPOCH)
        self.assertEqual(previous["result"], "early")
        self.assertEqual(current["result"], "supported")
        self.assertEqual(new.push(self.image(7, B), True)["request"], "quiet")
        self.assertEqual(new.push(self.image(9, C), True)["request"], "opened")

    def test_ignore_unusable_frames_without_picking_by_score(self):
        q = rq.Queue("s", "camera")
        q.push(self.image(0), True)
        self.assertEqual(q.push(self.image(0.5, None), False)["hold"], "early")
        self.assertEqual(
            q.push(self.image(2, B, frame=0), True)["hold"], "incomparable"
        )
        self.assertEqual(
            q.push(self.image(3, B, shift=130), True)["hold"], "incomparable"
        )
        self.assertEqual(
            q.push(self.image(4, None, score=0.1), False)["result"], "no_repeat"
        )
        self.assertIsNone(q.push(self.image(5, B), True)["result"])
        self.assertEqual(q.push(self.image(7, A), True)["result"], "supported")

    def test_no_silence_until_supported(self):
        for mode, after in [("merged", "opened"), ("after_attempt", "quiet")]:
            q = rq.Queue("s", "camera", mode)
            q.push(self.image(0), True)
            attempt = q.push(self.image(2), True)
            self.assertEqual(
                (attempt["result"], attempt["request"]), ("stationary", after)
            )
            self.assertEqual(
                q.push(self.image(4, B), True)["result"],
                "supported" if mode == "merged" else None,
            )
        q = rq.Queue("s", "camera")
        q.push(self.image(0), True)
        q.push(self.image(2, B), True)
        self.assertEqual(q.push(self.image(7.01, B), True)["request"], "opened")

    def test_timer_expires_without_followup_and_deadline_is_inclusive(self):
        q = rq.Queue("s", "camera")
        first = self.image(0)
        q.push(first, True)
        self.assertFalse(q.expire(rq.stamp(first) + timedelta(seconds=60)))
        self.assertEqual(q.push(self.image(60, B), True)["result"], "supported")
        q.interrupt()
        q.push(first, True)
        self.assertTrue(
            q.expire(rq.stamp(first) + timedelta(seconds=60, microseconds=1))
        )
        self.assertFalse(q.interrupt())
        q.push(first, True)
        self.assertEqual(q.push(self.image(61, B), True)["result"], "expired")
        self.assertTrue(q.interrupt())
        self.assertIsNone(q.push(self.image(63, A), True)["result"])

    def test_source_and_clock_fences(self):
        q = rq.Queue("s", "camera")
        q.push(self.image(2), True)
        for kw in (dict(source="other"), dict(scope="other")):
            with self.assertRaises(ValueError):
                q.push(self.image(4, B, **kw), True)
        self.assertEqual(
            q.push(self.image(4, B, view="turned"), True)["result"], "view_changed"
        )
        self.assertEqual(
            q.push(self.image(3, B, view="turned"), True)["result"], "clock_reset"
        )
        self.assertIsNone(q.anchor)
        self.assertEqual(
            q.push(self.image(4, C, frame=6, view="turned"), True)["hold"],
            "out_of_order",
        )
        self.assertEqual(
            q.push(self.image(7, B, view=""), True)["hold"], "missing_view"
        )
        self.assertIsNone(q.anchor)

    def test_alarm_has_priority_even_on_early_or_changed_exposure(self):
        for t, view in [(1, "lens"), (2, "lens"), (3, "turned"), (-1, "lens")]:
            q = rq.Queue("s", "camera")
            q.push(self.image(0), True)
            action = q.push(self.image(t, B, view=view, score=0.5), False)
            self.assertTrue(action["alarm"])
            self.assertNotEqual(action["result"], "supported")
            self.assertIsNone(q.anchor)

    def test_durable_resume_identity_duplicates_and_damage(self):
        q = rq.Queue("s", "camera")
        first = self.image(0)
        second = self.image(2, B)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state"
            q.push(first, True)
            pin = rq.freeze(path, q.snapshot())

            def restore(scope="s", img=first):
                return rq.Queue.recover(
                    path, pin, scope, "camera", "merged", lambda *_: img
                )

            with self.assertRaises(ValueError):
                restore("other")
            with self.assertRaises(ValueError):
                restore(img=self.image(0, B))
            resumed = restore()
            self.assertEqual(resumed.push(first, True)["hold"], "replay")
            self.assertEqual(resumed.push(second, True), q.push(second, True))
            quiet = q.push(self.image(4, None), False)
            self.assertIsNone(quiet["request"])
            path = Path(tmp) / "quiet"
            pin = rq.freeze(path, q.snapshot())
            frames = {rq.stamp(v).isoformat(): v for v in (second, self.image(4, None))}
            resumed = rq.Queue.recover(
                path, pin, "s", "camera", "merged", lambda t, _: frames[t]
            )
            self.assertEqual(
                resumed.push(self.image(7.1, B), True)["request"], "opened"
            )
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                restore()
