"""The read limit is process-wide and must not expand the model pool."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import BoundedSemaphore, Event, Lock

import pytest
from pydantic import ValidationError

from generic_agents import industry_video_inference as inference
from generic_agents.config import Settings
from generic_agents.fire_media_clock import UNKNOWN, Capture, Timeline, arrival_breaks
from generic_agents.models import now


def test_operator_limit_and_defaults(monkeypatch):
    monkeypatch.delenv('GA_VIDEO_WATCH_READERS',raising=False)
    assert Settings(_env_file=None).video_watch_readers==4
    for n in (4,6,8):
        monkeypatch.setenv('GA_VIDEO_WATCH_READERS',str(n))
        assert Settings(_env_file=None).video_watch_readers==n
    for value in ('0','9','-1','6.5','many'):
        monkeypatch.setenv('GA_VIDEO_WATCH_READERS',value)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)


def test_eight_readers_share_four_execution_slots(monkeypatch):
    entered, release = Event(),Event()
    guard = Lock()
    live, finished = set(),[]
    def predict(batch,ctx,pins,validate):
        with guard:
            live.add(ctx)
            assert len(live)<=4
            if len(live)==4:
                entered.set()
        try:
            assert release.wait(4)
        finally:
            with guard:
                live.remove(ctx)
                finished.append(ctx)
        return ctx
    monkeypatch.setattr(inference,'_infer',predict)
    with ThreadPoolExecutor(8) as pool:
        futures = [pool.submit(inference.infer,None,i,None) for i in range(8)]
        try:
            assert entered.wait(3)
            with guard:
                assert len(live)==4 and not finished
        finally:
            release.set()
        assert [f.result(timeout=4) for f in futures]==list(range(8))
    assert not live and sorted(finished)==list(range(8))


def test_queued_read_honors_revocation_and_never_uses_new_grant(monkeypatch):
    class Revoked(Exception):
        pass
    lanes = BoundedSemaphore(1)
    lanes.acquire()
    monkeypatch.setattr(inference,'_lanes',lanes)
    inspected = Event()
    calls = []
    monkeypatch.setattr(inference,'_infer',lambda *args:calls.append(args[1]))
    def check():
        inspected.set()
        raise Revoked()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(inference.infer,None,'old',None,check)
        try:
            assert inspected.wait(2)
            with pytest.raises(Revoked):
                future.result(timeout=1)
        finally:
            lanes.release()
    inference.infer(None,'active',None)
    assert calls==['active']


def test_authorization_checked_after_contention_and_slot_always_released(monkeypatch):
    class Lane:
        held = False
        def acquire(self, *, blocking=True, timeout=None):
            if not blocking:
                return False
            assert not self.held and 0<timeout<=.5
            self.held = True
            return True
        def release(self):
            assert self.held
            self.held = False
    lanes = Lane()
    monkeypatch.setattr(inference,'_lanes',lanes)
    def fail(*args):
        raise ValueError('stale lease')
    monkeypatch.setattr(inference,'_infer',lambda *args:pytest.fail('revoked read reached model'))
    with pytest.raises(ValueError,match='stale lease'):
        inference.infer(None,{},[],fail)
    assert not lanes.held
    monkeypatch.setattr(inference,'_infer',fail)
    with pytest.raises(ValueError,match='stale lease'):
        inference.infer(None,{},[])
    assert not lanes.held


def test_backlog_has_a_deadline(monkeypatch):
    lanes = BoundedSemaphore(1)
    lanes.acquire()
    monkeypatch.setattr(inference,'_lanes',lanes)
    monkeypatch.setattr(inference,'_QUEUE_TIMEOUT',.02)
    with pytest.raises(TimeoutError):
        inference.infer(None,{},[])
    assert not lanes.acquire(blocking=False)
    lanes.release()


def test_legacy_watch_and_camera_timestamp_breaks():
    t = now()
    frames = Capture()
    frames.extend((t+timedelta(milliseconds=i*300),bytes([i])) for i in range(4))
    frames.media = [(0,1),(2000000,6),(4000001,11),(5000000,1)]
    state = Timeline()
    state.before(frames,{})
    assert state.broken and state.data['gaps']==state.data['resets']==1
    assert arrival_breaks({},frames)=={2,3}
    data = {'sent':{'alarm':True}}
    for bad in (None,'not a clock',t.replace(tzinfo=None).isoformat()):
        assert arrival_breaks(dict(data,received_through=bad),frames)=={0,2,3}
    assert arrival_breaks(data,frames)=={0,2,3}
    for previous in (t+timedelta(microseconds=1),t,t-timedelta(seconds=2,microseconds=1)):
        assert arrival_breaks(dict(data,received_through=previous.isoformat()),frames)=={0,2,3}
    assert arrival_breaks(dict(data,received_through=(t-timedelta(seconds=2)).isoformat()),frames)=={2,3}


def test_missing_camera_clock_uses_same_known_samples_for_gap_and_maximum():
    t = now()
    frames = Capture()
    frames.extend((t+timedelta(milliseconds=i*300),bytes([i])) for i in range(3))
    frames.media = [(0,1),(UNKNOWN,6),(3000000,11)]
    state = Timeline()
    for part in state.sections(frames):
        state.before(part,{})
    assert state.data['missing'] == state.data['gaps'] == 1
    assert state.data['max_media_ms'] == 3000
    assert state.data['max_receive_ms'] == 300
