"""Pair exact persisted hints only, never invent a prior photo from the queue order."""
from datetime import timedelta
from hashlib import sha256
from time import sleep

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_hints, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.fire_review import FireFrame
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Audit, Evidence
from tests.test_fire_continuous_watch import start, picture
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _endpoint
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


FIRST = [.1,.2,.3,.4]
SECOND = [.14,.2,.34,.4]
OTHER = [.6,.7,.7,.8]


def _capture(client,station,monkeypatch,kind):
    wid,current,change = start(client,station)
    path = _endpoint(station[1],current)
    first = []
    second = picture('blue')[0][1]

    def stream(g,c,d,validate,submit):
        first.extend(picture('red')[0])
        for n,raw in enumerate((first[1],second)):
            if n:
                # The real ingestion boundary rejects photos from the future.
                sleep(2.05)
            frames = Capture()
            frames.append((first[0]+timedelta(seconds=n*2),raw))
            frames.media = [(n*2_000_000,1+n*8)]
            submit(frames)

    def infer(batch,context,*args):
        index = context['_segment']['batch']-1
        area = [FIRST,SECOND][index]
        features = (dict(box=OTHER,smoke_probability=.09,secondary_box=area,secondary_score=.78)
                    if kind=='secondary' else
                    dict(box=area,smoke_probability=.28,secondary_box=area,secondary_score=.30))
        result = dict(_frame(**features),alarm=False,category='weak',visibility='detail',reason='单帧疑点')
        if index:
            result['temporal_review'] = dict(earlier=first[0].isoformat(),kind=kind,
                                              prior_sha=sha256(first[1]).hexdigest(),box=area)
        return [result]

    def fail(p, identity, lease, stage, exc):
        raise exc
    monkeypatch.setattr(worker,'read_segment',stream)
    monkeypatch.setattr(worker,'infer',infer)
    monkeypatch.setattr(worker,'_blocked',fail)
    assert worker.watch_once(wid)
    for _ in range(2):
        process(wid)
    engine().dispose()
    assert not _ok(client.get(station[1]+'/alerts'))['total']
    return path,first[1],second,current.staff,change


@pytest.mark.parametrize('kind',['secondary','paired'])
def test_duty_list_requires_a_live_repeated_hint(client,station,monkeypatch,kind):
    from generic_agents import fire_hint_reporting
    path,_,_,staff,change = _capture(client,station,monkeypatch,kind)
    endpoint = station[1]+'/video-watch/smoke-review'
    current,prior = _ok(client.get(path+'?view=hints'))['frames']
    response = client.get(endpoint)
    assert 'no-store' in response.headers['cache-control']
    item, = _ok(response)['items']
    assert item['id']==current['id'] and item['comparison']['id']==prior['id']
    assert item['review_cue']==SECOND and item['expires_in']>0 and not item['label']
    assert not set(item).intersection(('sha','temporal','pair_source','signal','photo'))
    selected = endpoint+'?frame_id='+current['id']
    assert staff.get(endpoint).status_code==staff.get(selected).status_code==403
    assert client.get(endpoint+'?frame_id='+prior['id']).status_code==409
    with monkeypatch.context() as clock:
        expired = fire_hint_reporting.now()+timedelta(minutes=16)
        clock.setattr(fire_hint_reporting,'now',lambda: expired)
        assert not _ok(client.get(endpoint))['items'] and client.get(selected).status_code==409
    with monkeypatch.context() as broken:
        def unavailable(*args):
            raise OSError()
        broken.setattr(fire_hints,'_photo',unavailable)
        assert _ok(client.get(endpoint))['partial'] and client.get(selected).status_code==503
    _change(client,path,'hint_label',frame_id=current['id'],label='smoke')
    engine().dispose()
    saved, = _ok(client.get(endpoint))['items']
    assert saved['label']=='smoke' and saved['version']>item['version']
    with monkeypatch.context() as damaged:
        damaged.setattr(fire_hints,'intact',lambda *args: False)
        assert not _ok(client.get(endpoint))['items'] and client.get(selected).status_code==503
    assert not _ok(client.get(station[1]+'/alerts'))['total']
    _change(client,path,'hint_label',frame_id=current['id'],label='clear')
    assert not _ok(client.get(endpoint))['items']
    assert _ok(client.get(selected))['items'][0]['label']=='clear'
    _ok(change('stop'))
    assert not _ok(client.get(endpoint))['items'] and client.get(selected).status_code==409


def test_duty_second_marked_plume_survives_refresh(client,station,monkeypatch):
    path,*_ = _capture(client,station,monkeypatch,'secondary')
    endpoint = station[1]+'/video-watch/smoke-review'
    frame, = _ok(client.get(endpoint))['items']
    base = path+'/hint/'+frame['id']
    tasks = []
    for box in (SECOND,OTHER):
        _change(client,path,'hint_label',frame_id=frame['id'],label='smoke',region=box)
        engine().dispose()
        saved, = _ok(client.get(endpoint))['items']
        assert saved['region']==box and saved['label']=='smoke'
        payload = dict(confirmation=_ok(client.get(base+'/context'))['confirmation'])
        assert payload['confirmation']
        task = _ok(client.post(base+'/report',json=payload))['task_id']
        assert task not in tasks
        tasks.append(task)
        assert not _ok(client.get(endpoint))['items']
    _change(client,path,'hint_label',frame_id=frame['id'],label='smoke',region=SECOND)
    assert not _ok(client.get(endpoint))['items']


@pytest.mark.parametrize('kind',['secondary','paired'])
def test_reopen_exact_registered_hint_frames_then_label_and_stop(client,station,monkeypatch,kind):
    path,old,new,staff,change = _capture(client,station,monkeypatch,kind)
    def pending():
        return _ok(client.get(path+'?view=hints'))['frames']
    current,previous = pending()
    assert current['interval_ms']==2000 and current['review_cue']==SECOND
    assert current['comparison']==dict(id=previous['id'],at=previous['at'],box=FIRST,current=SECOND)
    assert not any(k in current for k in ('prior_sha','pair_source','receipt','temporal'))
    for card,raw in [(current,new),(previous,old)]:
        url = path+'/hint/'+card['id']
        assert client.get(url).content==raw and staff.get(url).status_code==403
    _change(client,path,'hint_label',frame_id=previous['id'],label='uncertain')
    engine().dispose()
    single, = pending()
    assert single['review_cue']==SECOND and single['earlier']==current['earlier']
    assert 'comparison' not in single
    _ok(change('stop'))
    assert client.get(path+'?view=hints').status_code==409
    assert client.get(path+'/hint/'+current['id']).status_code==409


def test_bad_or_unproven_partner_cannot_displace_single_original(client,station,monkeypatch):
    path,_,_,_,_ = _capture(client,station,monkeypatch,'secondary')
    def current():
        return _ok(client.get(path+'?view=hints'))['frames'][0]
    valid = current()
    previous = valid['comparison']['id']

    def exercise(model,key,fields,*,single=True):
        with Session(engine()) as db,db.begin():
            obj = db.get(model,key)
            before = {field:getattr(obj,field) for field in fields}
            for field,value in fields.items():
                setattr(obj,field,value)
        try:
            view = current()
            assert 'comparison' not in view
            assert ('review_cue' in view) is single
        finally:
            with Session(engine()) as db,db.begin():
                obj = db.get(model,key)
                for field,value in before.items():
                    setattr(obj,field,value)

    with Session(engine()) as db:
        prior = db.get(FireFrame,previous)
        second = db.get(FireFrame,valid['id'])
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=prior.workspace_id))
        audit = db.scalar(select(Audit).filter_by(action='industry.video.frame',object_id=prior.signal))
        old,latest,watch = prior.data,second.data,row.data
        identity = row.id
        receipt = audit.id,audit.data
        # A legacy receipt can remain visible on its own, never as a paired original.
        prior.data = {k:v for k,v in old.items() if k!='pair_source'}
        legacy = dict(prior.data,hint=fire_hints._integrity(prior))
        prior.data = {**old,'features':dict(old['features'],secondary_box=OTHER)}
        moved = dict(prior.data,hint=fire_hints._integrity(prior))
        second.data = dict(latest,temporal=dict(latest['temporal'],box=OTHER))
        wrong = dict(second.data,hint=fire_hints._integrity(second))
    exercise(FireFrame,previous,dict(data=legacy))
    exercise(FireFrame,previous,dict(data=moved))
    exercise(FireFrame,previous,dict(data=dict(old,hint='damaged')))
    exercise(Evidence,old['photo'],dict(sha256='0'*64))
    exercise(Audit,receipt[0],dict(data=dict(receipt[1],receipt='different-read')))
    exercise(FireFrame,valid['id'],dict(data=wrong),single=False)
    exercise(IndustryVideoWatch,identity,dict(data=dict(watch,activation=watch['activation']+1)),single=False)
    assert current()['comparison']==valid['comparison']
