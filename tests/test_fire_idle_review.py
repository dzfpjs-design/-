"""Optional smoke checks never wait behind or overtake a queued primary reader."""
from threading import BoundedSemaphore, Event, Lock

import pytest
from fastapi import HTTPException

from generic_agents import fire_interval, industry_video_inference as inference, industry_video_worker as video
from tests.test_fire_interval import group, row


@pytest.fixture(autouse=True)
def isolated_queue(monkeypatch):
    monkeypatch.setattr(inference, '_lanes', BoundedSemaphore(1))
    monkeypatch.setattr(inference, '_order', Lock())
    monkeypatch.setattr(inference, '_waiting', [])
    monkeypatch.setattr(inference, '_infer', lambda *args: pytest.fail('unexpected model call'))


def adjacent():
    batch, rows = group()
    batch.adjacent[14] = batch.interval[14][-1]
    rows[-1] = row(.45)
    return batch, rows


@pytest.mark.parametrize('reason', ['occupied', 'waiting', 'handoff'])
def test_no_fifo_or_score_when_busy(monkeypatch, reason):
    monkeypatch.setattr(inference, '_acquire_lane', lambda *args: pytest.fail('queued optional work'))
    batch, rows = adjacent()
    decision = fire_interval.Review()
    if reason == 'occupied':
        inference._lanes.acquire()
    elif reason == 'waiting':
        inference._waiting.append(Event())
    else:
        inference._order.acquire()
    waiting = inference._waiting.copy()
    try:
        stats = video._review_skipped(batch, rows, {'threshold': .5}, [], lambda: None, decision)
    finally:
        if reason == 'handoff':
            inference._order.release()
    assert stats == {'busy': 1}
    assert inference._waiting == waiting and not any(w.is_set() for w in waiting)
    assert not decision.spent and batch.media == [(0, 10), (300000, 14)]
    assert rows == [row(.36), row(.45)]


def test_adjacent_keeps_original_clock_and_authorization(monkeypatch):
    batch, rows = adjacent()
    checks = []
    def validate():
        checks.append(1)
    def score(pictures, context, pins, permission):
        assert context['_check_pairs'] and pins == ['pinned'] and permission is validate
        assert pictures == [batch.interval[14][-1][:2], batch[-1]]
        return [row(.61, pair_aligned=True), row(.45)]
    monkeypatch.setattr(inference, '_infer', score)
    stats = video._review_skipped(batch, rows, {'threshold': .5}, ['pinned'], validate, None)
    assert stats == {'checked': 1, 'confirmed': 1}
    assert len(checks) == 2 and rows[1]['alarm']
    assert rows[1]['media_clock'] == {'pts_us': 225000, 'ordinal': 13}
    assert inference._lanes.acquire(blocking=False)


def test_interval_yields_to_primary_and_keeps_already_verified_picture(monkeypatch):
    batch, rows = group()
    decision, primary = fire_interval.Review(), Event()
    def score(pictures, context, pins, permission):
        assert context['_check_pairs'] and not primary.is_set()
        inference._waiting.append(primary)
        return [row(.61, pair_aligned=True), row(.33)]
    monkeypatch.setattr(inference, '_infer', score)
    stats = video._review_skipped(batch, rows, {'threshold': .5}, [], lambda: None, decision)
    assert primary.is_set() and not inference._waiting and not inference._lanes.acquire(blocking=False)
    assert stats == {'interval_checked': 1, 'interval_confirmed': 1, 'busy': 1}
    assert decision.spent and rows[1]['alarm']
    assert batch[1] == batch.interval[14][0][:2] and batch.media[1] == (75000, 11)


def test_interval_busy_does_not_spend_check_or_fabricate_negatives():
    batch, rows = group()
    decision = fire_interval.Review()
    checks = []
    with inference._lanes:
        stats = video._review_skipped(batch, rows, {'threshold': .5}, [], lambda: checks.append(1), decision)
    assert len(checks) == 1
    assert stats == {'busy': 1} and not decision.spent
    assert len(batch) == 2 and rows == [row(.36), row(.33)]


def test_revocation_is_not_downgraded_to_busy(monkeypatch):
    batch, rows = adjacent()
    def revoke(*args):
        raise HTTPException(409)
    monkeypatch.setattr(inference, '_infer', revoke)
    with pytest.raises(HTTPException):
        video._review_skipped(batch, rows, {'threshold': .5}, [], lambda: None, None)
    assert inference._lanes.acquire(blocking=False) and len(batch) == 2


def test_busy_midstream_successor_restores_only_its_own_slot():
    batch,_=group()
    rows=[row(.43,view_stable=True),row(.1,view_stable=True)]
    decision=fire_interval.Review()
    decision.spent=True
    inference._lanes.acquire()
    assert video._review_skipped(batch,rows,{'threshold':.5},[],lambda:None,decision)=={'busy':1}
    assert decision.spent and not decision.followed
    assert len(batch)==len(rows)==2
