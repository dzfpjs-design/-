"""CPU-only review boundaries. Real child restart requires explicitly supplied local files."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest import TestCase, skipUnless
from unittest.mock import Mock

from generic_agents import fire_rapid_review as rapid
from scripts.fire_watch_timed import Queue


@skipUnless(find_spec("numpy"), "Needs NumPy in the vision environment")
class Detection(TestCase):
    def test_first_valid_top_box_and_stable_ties(self):
        import numpy as np

        scores = np.array([[100, 100, 0, 20, .99], [512, 256, 512, 128, .75],
                           [256, 256, 32, 32, .75]], dtype=np.float32)
        self.assertEqual(rapid._top(scores.T[None]), (.75, [.25, .1875, .75, .3125]))

    def test_threshold_is_inclusive_and_clips_to_image(self):
        import numpy as np

        data = np.array([0, 1024, 256, 512, .5], dtype=np.float32).reshape(1, 5, 1)
        self.assertEqual(rapid._top(data), (.5, [0, .75, .125, 1]))
        data[0, 4, 0] = .49999
        self.assertEqual(rapid._top(data), (None, None))

    def test_invalid_output_rejected_as_a_whole(self):
        import numpy as np

        for data in [np.zeros(shape) for shape in ((1, 5, 0), (2, 5, 2), (5, 1), (1, 6, 1))]:
            with self.assertRaises(ValueError):
                rapid._top(data)
        for index, bad in ((4, 1.01), (4, -.01), (4, float("nan")), (0, float("inf"))):
            data = np.ones((1, 5, 2))
            data[0, index, 1] = bad
            with self.assertRaises(ValueError):
                rapid._top(data)


class Replies(TestCase):
    def test_exposure_revision_and_region_must_agree(self):
        identity = sha256(b"first").hexdigest()
        row = dict(revision=rapid.REVISION, image=identity, score=.5, box=[.2, .4, .3, .5])
        self.assertEqual(rapid._verify(row, identity), row["box"])
        self.assertIsNone(rapid._verify(dict(row, score=None, box=None), identity))
        for change in (dict(image=sha256(b"other").hexdigest()), dict(revision="0"*64),
                       dict(score=True), dict(score=.4999), dict(score=None), dict(box=None),
                       dict(box=[.2, .4, .2, .5]), dict(box=[0, .4, .3, 1.1]), dict(extra=0)):
            with self.subTest(fields=tuple(change)), self.assertRaises(ValueError):
                rapid._verify(row | change, identity)

    def test_closed_or_invalid_input_never_launches(self):
        worker = rapid.RapidReview(Path.cwd()/"unused", Path.cwd()/"absent")
        with self.assertRaises(ValueError):
            worker(b"")
        worker.close()
        with self.assertRaises(RuntimeError):
            worker(b"bytes")
        self.assertEqual(worker.snapshot()["requested"], 0)
        self.assertEqual(worker.snapshot()["started"], 0)


class Recovery(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.image = self.root/"frame.jpg"
        self.image.write_bytes(b"local fixture")
        self.fingerprint = sha256(self.image.read_bytes()).hexdigest()
        self.pool = ThreadPoolExecutor(1)
        self.addCleanup(self.pool.shutdown)

    def offer(self, queue):
        return queue.offer(self.image.name, self.fingerprint, time.monotonic_ns())

    def test_busy_and_cancelled_waiting_slot(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def locate(raw):
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test barrier timed out")
            return [.1, .2, .3, .4]

        q = Queue(self.pool, locate, self.root)
        first = self.offer(q)
        self.assertTrue(started.wait(2))
        waiting = self.offer(q)
        self.assertIsNone(self.offer(q))
        self.assertTrue(waiting.cancel())
        replacement = self.offer(q)
        self.assertIsNotNone(replacement)
        self.assertIsNone(self.offer(q))
        release.set()
        for job in (first, replacement):
            row = job.result(timeout=3)
            self.assertEqual(row["state"], "located")
            self.assertGreaterEqual(row["total_ms"]+.001, row["run_ms"]+row["wait_ms"])

    def test_inference_failure_releases_capacity(self):
        locate = Mock(side_effect=[EOFError(), ValueError(), None, [.1, .2, .3, .4]])
        q = Queue(self.pool, locate, self.root)
        self.assertEqual([self.offer(q).result(timeout=3)["state"] for _ in range(4)],
                         ["unavailable", "unavailable", "empty", "located"])

    def test_corrupt_photo_and_failed_submit_do_not_leak_slots(self):
        broken = Mock()
        broken.submit.side_effect = RuntimeError("offline")
        locate = Mock(return_value=None)
        q = Queue(broken, locate, self.root)
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                self.offer(q)
        q.pool = self.pool
        for _ in range(3):
            with self.assertRaises(ValueError):
                q.offer(self.image.name, "a"*64, time.monotonic_ns()).result(timeout=3)
        locate.assert_not_called()
        self.assertEqual(self.offer(q).result(timeout=3)["state"], "empty")

    @skipUnless(all(os.getenv(n) for n in ("GA_RAPID_WEIGHT", "GA_RAPID_PHOTO", "GA_SMOKE_PYTHON")),
                "Opt in with the local detector, photo and isolated interpreter")
    def test_real_child_exit_then_recovery(self):
        raw = Path(os.environ["GA_RAPID_PHOTO"]).read_bytes()
        if os.getenv("GA_RAPID_PHOTO_SHA"):
            self.assertEqual(sha256(raw).hexdigest(), os.environ["GA_RAPID_PHOTO_SHA"])
        with rapid.RapidReview(os.environ["GA_SMOKE_PYTHON"], os.environ["GA_RAPID_WEIGHT"]) as model:
            first = model(raw)
            original = model._worker
            self.assertIsNone(original.poll())
            original.kill()
            original.wait(timeout=5)
            self.assertEqual(model(raw), first)
            recovered = model._worker
            self.assertIsNot(recovered, original)
            self.assertIsNone(recovered.poll())
            self.assertEqual(model(raw), first)
            self.assertIs(recovered, model._worker)
            stats = model.snapshot()
            self.assertEqual((stats["started"], stats["requested"], stats["failed"]), (2, 3, 0))
            self.assertEqual(stats["empty" if first is None else "located"], 3)
        self.assertIsNotNone(recovered.poll())
