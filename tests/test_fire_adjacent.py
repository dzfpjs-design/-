"""The lookback is bound to one stream, capture clock, authority and real primary evidence."""
from datetime import timedelta
from hashlib import sha256
import os
import struct
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_segment as segment, industry_video_worker as video
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_adjacent import CameraPipe, recover
from generic_agents.fire_media_clock import Capture, UNKNOWN
from generic_agents.instance_live_video_runner import consecutive
from generic_agents.models import Audit, Observation, now
from tests.test_fire_continuous_watch import start, picture
from tests.test_industry_video import station
from tests.test_setup_trial import _ok

BOX = [.20,.22,.32,.41]
OTHER = [.55,.42,.79,.80]


def score(p=.45, box=BOX, **kw):
    alarm = p >= .5
    return dict(smoke_probability=p, alarm=alarm, box=box, secondary_score=.05,
                follow_up=alarm, category='alert' if alarm else 'insufficient', reason='需现场核实', **kw)


def separated(n=5, second=OTHER, first=BOX):
    from tests.test_fire_review import _media
    batch, rows, checks = Capture(), [], []
    origin = now() - timedelta(milliseconds=10+n*32)
    for j in range(1, n+1):
        stamp = origin + timedelta(milliseconds=j*32)
        batch.append((stamp, _media(j+3)))
        batch.media.append((j*32000, j*2))
        batch.deliveries.append(stamp+timedelta(milliseconds=1))
        if j not in (2, 4):
            rows.append(score(.1, view_stable=True, visibility='detail'))
            continue
        before = stamp-timedelta(milliseconds=16)
        batch.adjacent[j*2] = (before, _media(j//2), j*32000-16000, j*2-1)
        batch.lookback_deliveries[before,j*2-1] = before+timedelta(milliseconds=1)
        box = first if j == 2 else second
        anchor = score(.44 if j == 2 else .46, box, view_stable=True, visibility='detail')
        rows.append(anchor)
        checks.extend([score(.82 if j == 2 else .73, box, follow_up_box=box, pair_aligned=True,
                             view_stable=True, visibility='detail'), dict(anchor)])
    return batch, rows, checks


@pytest.mark.parametrize('size', [4, 5])
def test_two_independent_alarms_survive_with_their_own_clocks_and_receipts(size):
    from generic_agents.fire_batch_locations import select as locations
    batch, rows, checks = separated(size)
    originals = list(batch)
    assert recover(batch, rows, dict(threshold=.5), [], lambda:None,
                   lambda *_: checks) == dict(checked=2, confirmed=2)
    assert len(batch) == len(rows) == len(batch.media) == len(batch.deliveries) == size+2
    assert [x for x, r in zip(batch,rows) if not r['alarm']] == originals
    assert batch.deliveries == sorted(batch.deliveries)
    for i, number in ((1,4),(4,8)):
        at, raw, pts, n = batch.adjacent[number]
        assert batch[i] == (at, raw) and batch.media[i] == (pts,n)
        assert batch.deliveries[i] == batch.lookback_deliveries[at,n]
        assert rows[i]['adjacent']['trigger_sha'] == sha256(batch[i+1][1]).hexdigest()
    assert locations(batch,rows,1,[],set(),.5) == (1,[4])
    assert locations(list(batch),rows,1,[],set(),.5) == (1,[])
    rows[4]['adjacent']['trigger_ordinal'] = 42
    assert locations(batch,rows,1,[],set(),.5) == (1,[])


@pytest.mark.parametrize('problem', ['same', 'close', 'uncertain', 'pan', 'unbound', 'stale',
                                     'timing', 'duplicate', 'missing', 'first_missing'])
def test_never_split_ambiguous_or_unbound_lookback(problem):
    second = {'same': BOX, 'close': [.33,.22,.45,.41]}.get(problem, OTHER)
    batch, rows, checks = separated(second=second)
    if problem == 'uncertain':
        checks[2].pop('view_stable')
    elif problem == 'pan':
        rows[2]['view_changed'] = True
    elif problem == 'unbound':
        checks[3]['box'] = BOX
    elif problem == 'stale':
        checks[2]['observation_issue'] = 'stale'
    elif problem == 'timing':
        batch.adjacent[8] = (*batch.adjacent[8][:2], batch.media[3][0], 7)
    elif problem == 'duplicate':
        batch.adjacent[8] = (batch.adjacent[8][0], batch.adjacent[4][1], *batch.adjacent[8][2:])
    elif problem in ('missing', 'first_missing'):
        key = 4 if problem == 'first_missing' else 8
        del batch.lookback_deliveries[batch.adjacent[key][0],key-1]
    recover(batch, rows, dict(threshold=.5), [], lambda:None, lambda *_:checks)
    assert len(batch) == len(rows) == len(batch.media) == len(batch.deliveries) == 6
    assert [r['adjacent']['trigger_ordinal'] for r in rows if r['alarm']] == [
        8 if problem == 'first_missing' else 4]


def sample():
    batch = Capture()
    batch.append((now(),picture('blue')[0][1]))
    batch.media.append((450000,6))
    batch.adjacent[6] = (batch[0][0]-timedelta(milliseconds=100),picture('red')[0][1],350000,5)
    return batch


def review(batch, rows, target, *, anchor=None):
    def infer(pairs, context, pins, validate):
        assert context['_check_pairs'] and pins == ['primary','secondary']
        assert pairs == [batch.adjacent[6][:2],batch[0]]
        return [target,anchor or score()]
    return recover(batch, rows, dict(threshold=.5), ['primary','secondary'], lambda:None, infer)


def test_real_evidence_is_inserted_in_order_without_overwriting_sample():
    batch = sample()
    rows = [score()]
    original = batch[0]
    answer = review(batch,rows,score(.51,pair_aligned=True))
    assert answer == dict(checked=1,confirmed=1)
    assert batch == [batch.adjacent[6][:2],original]
    assert batch.media == [(350000,5),(450000,6)]
    assert rows[0]['alarm'] and rows[0]['media_clock']==dict(pts_us=350000,ordinal=5)
    assert rows[0]['adjacent']['trigger_sha'] == sha256(original[1]).hexdigest()
    assert rows[1]==score()


@pytest.mark.parametrize('proposal',[
    score(.499,pair_aligned=True),score(.6,OTHER,pair_aligned=True),score(.6,pair_aligned=False),
    score(.6),score(.6,pair_aligned=True,signal_missing=True),score(.6,pair_aligned=True,view_changed=True),
    score(.6,pair_aligned=True,comparison_failed=True)])
def test_unconfirmed_frame_never_changes_the_result(proposal):
    batch = sample()
    rows = [score()]
    assert not review(batch,rows,proposal)['confirmed']
    assert rows == [score()] and len(batch)==1


@pytest.mark.parametrize('row',[score(.399),score(.5),score(.45,view_changed=True),
                                score(.41,signal_missing=True),score(.43,None),
                                score(.44,view_check='transition'),score(.45,view_unverified=True)])
def test_regular_alarm_and_unsafe_anchors_do_not_trigger_another_call(row):
    def never(*args):
        pytest.fail('unexpected lookback')
    assert recover(sample(),[row],dict(threshold=.5),[],never,never) is None


def test_limit_extra_work_and_never_feed_supplemental_results_back_to_history():
    batch = Capture()
    rows = []
    for i,p in enumerate((.41,.48,.42,.46,.45)):
        t = now()+timedelta(seconds=i)
        batch.append((t,b'blue'))
        batch.media.append((i*1000000+200000,i*2+2))
        batch.adjacent[i*2+2] = (t-timedelta(milliseconds=100), b'red', i*1000000+100000, i*2+1)
        rows.append(score(p))
    def check(pairs,context,pins,validate):
        assert len(pairs) == 4
        assert pairs[1] == batch[1] and pairs[3] == batch[3]
        return [score(.55,pair_aligned=True),score(.48),score(.65,pair_aligned=True),score(.46)]
    stats = recover(batch,rows,dict(threshold=.5),[],lambda:None,check)
    assert stats == dict(checked=2,confirmed=2)
    assert len(batch)==6 and batch.media[3][1]==7 and rows[3]['smoke_probability']==.65


def test_only_regular_inference_can_advance_the_window(monkeypatch):
    from generic_agents import fire_inference_worker as child, industry_video_inference as inference
    pins=['a','b']
    monkeypatch.setattr(inference,'runtime',lambda:('py','av',dict(zip(inference._PINS,pins,strict=True))))
    monkeypatch.setattr(child,'analyze',lambda *_:[dict(_next_window={'batch':3})])
    window={'history':{'batch':2}}
    for optional in (True,True,False):
        result=inference._infer([],dict(_segment=window,_check_pairs=optional),pins,lambda:None)
        assert result==[{}] and window['history']=={'batch':2 if optional else 3}


def test_no_neighbor_through_hidden_clock_reset_or_resize():
    prior = 100000,800,600
    for value in (None, 100, 80, 2401):
        frame = SimpleNamespace(pts=value,time_base=.001,width=800,height=600)
        assert not consecutive(prior,frame)[1]
    frame = SimpleNamespace(pts=150,time_base=.001,width=800,height=600)
    assert consecutive(prior,frame)[1]
    frame.width=801
    assert not consecutive(prior,frame)[1]


def test_never_bridge_gap_or_reuse_a_replayed_frame():
    reader = CameraPipe(True)
    t = now()
    r = t+timedelta(milliseconds=300)
    skipped = (t+timedelta(milliseconds=220),b'candidate',220000,3)
    assert not reader._continuous(skipped,r,b'current',300000,4)
    reader.last = t,b'first',1000,1
    assert reader._continuous(skipped,r,b'current',300000,4)
    assert not reader._continuous(skipped,r,b'candidate',300000,4)
    assert not reader._continuous(skipped,r,b'current',300000,5)
    assert not reader._continuous(skipped,r,b'current',500000,4)
    assert not reader._continuous(skipped,r,b'current',UNKNOWN,4)
    assert not reader._continuous(skipped,r+timedelta(seconds=1),b'current',300000,4)
    reader.last = t,b'first',UNKNOWN,1
    assert not reader._continuous(skipped,r,b'current',300000,4)


def test_incomplete_next_packet_cannot_hold_a_complete_frame_until_timeout():
    read_fd,write_fd = os.pipe()
    tick = time.monotonic()
    pipe = os.fdopen(read_fd,'rb',buffering=0)
    called = []
    proc = SimpleNamespace(stdout=pipe, poll=lambda:None, kill=lambda:None)
    raw = picture('red')[0][1]
    try:
        os.write(write_fd,struct.pack('>qII',100000,1,len(raw))+raw+struct.pack('>q',200000))
        segment.batches(proc,tick+3,lambda b:called.append((time.monotonic()-tick,b)),clocked=True)
        assert len(called)==1 and 1.49 <= called[0][0] < 2.8
        assert called[0][1][0][1]==raw and called[0][1].media==[(100000,1)]
    finally:
        pipe.close()
        os.close(write_fd)


@pytest.mark.parametrize('outcome',['disabled','revoke','failure','changed','stable'])
def test_check_and_commit_are_bound_to_current_grant(client,station,monkeypatch,outcome):
    wid, current, change = start(client,station)
    monkeypatch.setattr(settings(),'video_watch_adjacent',outcome!='disabled')
    calls=[]
    def infer(frames, context, pins, validate):
        calls.append(len(frames))
        if len(calls)==1:
            context['_segment']['history']={'after':'must never feed backwards'}
            return [score()]
        assert 'history' not in context['_segment']
        if outcome=='revoke':
            _ok(change('stop'))
        if outcome=='failure':
            raise TimeoutError('optional detector')
        return [score(.59,pair_aligned=True, view_stable=outcome=='stable',
                      view_changed=outcome=='changed'),score()]
    def stream(gw,ch,deadline,validate,submit):
        time.sleep(.13)
        submit(sample())
    monkeypatch.setattr(video,'read_segment',stream)
    monkeypatch.setattr(video,'infer',infer)
    assert video.watch_once(wid)
    assert calls==([1] if outcome=='disabled' else [1,2])
    engine().dispose()
    with Session(engine()) as db:
        frames = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame')).all()
        if outcome=='stable':
            rec, = frames
            assert rec.data['adjacent']['trigger_ordinal']==6
            assert db.get(Observation,rec.object_id).data['attributes']['smoke_probability']==.59
        else:
            assert not frames
        if outcome=='revoke':
            assert not current()['active']
        else:
            assert current()['latest']['alarm']==(outcome=='stable')
