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


@pytest.mark.parametrize('readers,enabled,limit,seconds', [
    (4,4,60,60),(4,5,60,12),(4,8,60,12),(8,8,60,30),
    (8,8,19,19),(8,8,12,12),(8,9,60,12),(6,7,60,12),(6,5,60,30),
])
def test_rotation_respects_both_concurrency_and_read_permission(monkeypatch,readers,enabled,limit,seconds):
    from types import SimpleNamespace
    from generic_agents import industry_video_worker as worker
    monkeypatch.setattr(worker.settings(),'video_watch_readers',readers)
    row = SimpleNamespace(workspace_id='scope',data=dict(continuous=True,continuous_seconds=limit))
    db = SimpleNamespace(scalars=lambda query:SimpleNamespace(all=lambda:list(range(enabled))))
    assert worker._duration(db,row)==seconds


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
    lanes = BoundedSemaphore(1)
    lanes.acquire()
    monkeypatch.setattr(inference,'_lanes',lanes)
    def fail(*args):
        raise ValueError('stale lease')
    monkeypatch.setattr(inference,'_infer',lambda *args:pytest.fail('revoked read reached model'))
    with ThreadPoolExecutor(1) as pool:
        blocked = pool.submit(inference.infer, None, {}, [], fail)
        wait_for_queue(1)
        with inference._order:
            inference._handoff()
        with pytest.raises(ValueError,match='stale lease'):
            blocked.result(timeout=2)
    assert lanes.acquire(blocking=False)
    lanes.release()
    monkeypatch.setattr(inference,'_infer',fail)
    with pytest.raises(ValueError,match='stale lease'):
        inference.infer(None,{},[])
    assert lanes.acquire(blocking=False)
    lanes.release()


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


@pytest.mark.parametrize('times,lengths', [
    ([UNKNOWN, 0, 250_000, 500_000], [1, 3]),
    ([0, UNKNOWN, UNKNOWN, 750_000], [1, 2, 1]),
    ([0, 250_000, UNKNOWN], [2, 1]),
    ([UNKNOWN]*5, [5]),
    ([0, 250_000, 500_000], [3]),
    ([0, UNKNOWN, 500_000, UNKNOWN, 1_000_000], [1, 1, 1, 1, 1]),
])
def test_untimed_runs_preserve_order_but_never_join_neighboring_evidence(times, lengths):
    clock = Timeline()
    batch = Capture()
    start = now()
    for i, pts in enumerate(times):
        batch.append((start+timedelta(milliseconds=250*i),bytes([i])))
        batch.media.append((pts, i+1))
        if pts != UNKNOWN:
            batch.adjacent[i+1] = bytes([i])
    parts = list(clock.sections(batch))
    assert [len(part) for part in parts] == lengths
    assert [item for part in parts for item in part] == batch
    assert [item for part in parts for item in part.media] == batch.media
    window = {'history': {'old': True}}
    for i, part in enumerate(parts):
        assert set(part.adjacent) == {n for pts,n in part.media if pts != UNKNOWN}
        clock.before(part,window)
        assert clock.broken == (part.media[0][0] == UNKNOWN)
        if i or clock.broken:
            assert 'history' not in window
        window['history'] = {'batch':i+1}
        results = [dict(alarm=True) for _ in part]
        clock.after(part,results,window)
        assert all(x['alarm'] for x in results)
        assert ('history' in window) == (not clock.broken)
    assert clock.data['missing'] == times.count(UNKNOWN)
    assert clock.data['samples'] == len(times)
    assert clock.data['resets'] == clock.data['gaps'] == 0
    assert len(clock.recent) == (0 if times[-1]==UNKNOWN else lengths[-1])


def test_only_post_gap_frame_can_corroborate_next_review():
    from hashlib import sha256
    start = now()
    timeline = Timeline()
    window = {}
    frames = Capture()
    for i, pts in enumerate([0, UNKNOWN, 500_000, 750_000, 1_000_000]):
        frames.append((start+timedelta(milliseconds=i*250),bytes([i])))
        frames.media.append((pts,i+1))
    for part in timeline.sections(frames):
        timeline.before(part,window)
        timeline.after(part,[{} for _ in part],window)
    assert len(timeline.recent) == 3
    batch = Capture()
    reviews = []
    for i, old in enumerate((0,1,2)):
        stamp, image = frames[old]
        t = 2_500_000+i*250_000
        batch.append((start+timedelta(microseconds=t), bytes([i+5])))
        batch.media.append((t,i+6))
        reviews.append(dict(temporal_review=dict(earlier=stamp.isoformat(),prior_sha=sha256(image).hexdigest())))
    timeline.before(batch,window)
    timeline.after(batch,reviews,window)
    assert ['temporal_review' in r for r in reviews] == [False,False,True]
    assert reviews[-1]['temporal_review']['media_interval_us'] == 2_500_000
    assert timeline.data['withheld'] == 2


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


def wait_for_queue(length):
    from time import monotonic, sleep
    end = monotonic() + 1
    while monotonic() < end:
        with inference._order:
            if len(inference._waiting) == length:
                return
        sleep(.005)
    pytest.fail('Camera did not queue')


@pytest.mark.parametrize('capacity, revoke', [(1, False), (1, True), (2, False)])
def test_waiting_camera_keeps_one_slot_during_recheck(monkeypatch, capacity, revoke):
    lanes = BoundedSemaphore(capacity)
    for _ in range(capacity):
        lanes.acquire()
    validating, resume, scored = Event(), Event(), []
    monkeypatch.setattr(inference, '_lanes', lanes)
    monkeypatch.setattr(inference, '_infer', lambda batch, *args: scored.append(batch))

    def check():
        validating.set()
        assert resume.wait(3)
        if revoke:
            raise ValueError('permission withdrawn')

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(inference.infer, 'old', {}, None, check)
        try:
            assert validating.wait(2)
            with inference._order:
                inference._handoff()
            with pytest.raises(TimeoutError, match='optional'):
                inference.inspect_detail(None, None, {}, None, None)
            second = pool.submit(inference.infer, 'new', {}, None)
            wait_for_queue(1)
            if capacity == 2:
                with inference._order:
                    inference._handoff()
                second.result(timeout=1)
                assert scored == ['new']
        finally:
            resume.set()
        if revoke:
            with pytest.raises(ValueError, match='withdrawn'):
                first.result(timeout=2)
        else:
            first.result(timeout=2)
        second.result(timeout=2)
    assert scored == (['new'] if revoke else ['old', 'new'] if capacity == 1 else ['new', 'old'])
    assert not inference._waiting
    for _ in range(capacity):
        assert lanes.acquire(blocking=False)
    assert not lanes.acquire(blocking=False)
