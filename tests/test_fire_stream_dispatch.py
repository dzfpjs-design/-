"""Keep original alerts independent of busy, stalled and failed supplemental jobs."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import Mock

try:
    from scripts import fire_stream_dispatch as dispatch, fire_stream_latency as timing
except ModuleNotFoundError as exc:
    if exc.name not in ("numpy", "torch", "cv2", "onnxruntime", "PIL", "safetensors", "scipy"):
        raise
    raise unittest.SkipTest("requires local smoke model dependencies") from exc

A = [.1, .3, .17, .36]


def cue():
    return dict(alarm=False, follow_up=False, follow_up_box=None, smoke_probability=.25, box=A,
                secondary_score=.15, secondary_box=None, observation_issue="single_frame")


class ReviewCapacity(unittest.TestCase):
    def test_stalled_engine_has_finite_capacity_and_cannot_hold_alarm(self):
        started, finish = Event(), Event()

        class Stall:
            def predict(self, raw):
                started.set()
                if not finish.wait(3):
                    raise TimeoutError
                return dict.fromkeys(dispatch.demand.policy.HEADS)

        with ThreadPoolExecutor(1) as pool:
            lane = dispatch.ReviewLane(Stall(), pool)
            waiting = lane.offer(cue(), b"1")
            try:
                self.assertTrue(started.wait(1))
                next_job = lane.offer(cue(), b"2")
                self.assertEqual(lane.offer(cue(), b"3")[:2], ("busy", None))
                alarm = dict(cue(), alarm=True, follow_up=True, follow_up_box=A)
                self.assertEqual(lane.offer(alarm, b"4")[:2], ("base", A))
                self.assertFalse(waiting.done())
            finally:
                finish.set()
            for job in (waiting, next_job):
                self.assertEqual(job.result(timeout=1)[:2], ("called", None))
            self.assertEqual(lane.offer(cue(), b"5").result(timeout=1)[:2], ("called", None))

    def test_broken_pool_returns_slots_and_never_changes_main_result(self):
        model = Mock()
        with ThreadPoolExecutor(1) as pool:
            lane = dispatch.ReviewLane(model, pool)
        for j in range(4):
            self.assertEqual(lane.offer(cue(), bytes([j]))[:2], ("unavailable", None))
        self.assertEqual(lane.offer(dict(cue(), follow_up=True, follow_up_box=A), b"a")[:2], ("base", A))
        model.predict.assert_not_called()

    def test_exception_in_localizer_cannot_reserve_capacity_permanently(self):
        model = Mock()
        model.predict.side_effect = [Exception("engine restarted")]*3+[dict.fromkeys(dispatch.demand.policy.HEADS)]
        with ThreadPoolExecutor(1) as pool:
            lane = dispatch.ReviewLane(model, pool)
            for status in ["unavailable"]*3+["called"]:
                self.assertEqual(lane.offer(cue(), b"a").result(timeout=1)[:2], (status, None))

    def test_replay_distinguishes_arrival_from_inference_time(self):
        first = dict(status="called", base_ns=10**8, total_ns=3*10**9, alarm=False, base=None, final=A)
        next_alarm = dict(status="base", base_ns=10**8, total_ns=10**8, alarm=True, base=A, final=A)
        archive = [first, next_alarm]
        regular = timing.timeline(archive, [0., 1.], False)
        with_extra = timing.timeline(archive, [0., 1.], True)
        self.assertEqual((regular[1]["wait_ns"], with_extra[1]["wait_ns"]), (0, 2*10**9))
        self.assertEqual(timing.delay(regular, [(0, [A]), (1, [A])], 0), 1100000000)
        self.assertEqual(timing.delay(with_extra, [(0, [A]), (1, [A])], 0), 3000000000)
        with self.assertRaises(ValueError):
            timing.timeline(archive, [1., 1.], True)
        with self.assertRaises(ValueError):
            timing.timeline([dict(first, total_ns=0)], [0.], True)
