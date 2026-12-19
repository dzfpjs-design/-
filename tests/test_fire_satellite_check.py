"""Operator receives the next matching acquisition, never a schedule as evidence."""
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.industry_himawari import HimawariWatch as Watch
from generic_agents.models import now
from tests.test_fire_hint_reporting import lead,station  # noqa: F401
from tests.test_fire_himawari import worker,simulate,verify_job,count,due
from tests.test_setup_trial import _ok


def register(client,url,sensor,**point):
    grants = url+'/observation-grants'
    pair = _ok(client.post(grants+'/himawari'))
    body = {**sensor,**pair,'source':'satellite','metric':'thermal_anomaly',
            'threshold':None,'himawari':point or dict(longitude=117., latitude=24.009),
            'max_age_seconds':1800}
    version = _ok(client.put(grants,json=body))['version']
    return grants,dict(body,version=version)


def schedule(ws,seconds=60,**patch):
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Watch).filter_by(workspace_id=ws))
        row.due = now()+timedelta(seconds=seconds)
        row.data = {**row.data,**patch}
        return row.due


def arrive(monkeypatch,ws):
    # Bring the fixture scan into the review window without changing the clock of the camera.
    simulate(monkeypatch)
    at = now()
    if at-worker._latest(at)>timedelta(minutes=17):
        at += timedelta(minutes=10)
    monkeypatch.setattr(worker,'now',lambda:at)
    due(ws)
    assert worker.watch_once(ws)
    verify_job(ws)
    assert count(ws)==1


def test_next_receipt_is_separate_from_observations(client,station,lead,monkeypatch):  # noqa: F811
    ws,url,_,_,sensor = station
    _,_,read,vote = lead
    assert 'satellite_check' not in read()
    grants,body = register(client,url,sensor)
    when = schedule(ws)
    token = vote()
    note = read()
    assert token and note['active'] and not note['related']
    wait = note['satellite_check']
    assert datetime.fromisoformat(wait['next_attempt'])==when and 0<wait['refresh_in']<=30
    assert not count(ws) and not _ok(client.get(url+'/tasks'))['items']
    assert read()['confirmation']==token
    arrive(monkeypatch,ws)
    engine().dispose()
    current = read()
    assert current['confirmation']==token and 'satellite_check' not in current
    heat, = current['related']
    assert heat['kind']=='thermal' and heat['level']=='watch'
    assert not _ok(client.get(url+'/tasks'))['items']
    _ok(client.put(grants,json=dict(body,bound=False)))
    data = read()
    assert 'satellite_check' not in data and not data['related']


def test_wrong_object_out_of_view_and_inactive_plans_stay_out(client,station,lead):  # noqa: F811
    ws,url,_,_,sensor = station
    _,_,read,_ = lead
    grants,body = register(client,url,sensor,longitude=119.,latitude=24.)
    schedule(ws)
    assert 'satellite_check' not in read()
    other = _ok(client.post(grants+'/monitoring-objects',json={'name':'另一林班'}))
    register(client,url,dict(sensor,entity_id=other['id']))
    with Session(engine()) as db, db.begin():
        for plan in db.scalars(select(Watch).filter_by(workspace_id=ws)):
            plan.due = now()+timedelta(minutes=1)
    assert 'satellite_check' not in read()


def test_a_lease_or_failure_is_never_the_time_of_the_next_image(client,station,lead):  # noqa: F811
    ws,url,_,_,sensor = station
    _,_,read,_ = lead
    grants,body = register(client,url,sensor)
    for seconds,state in ((-1,'waiting'),(960,'waiting'),(24,'receiving'),(56,'retry'),(30,'pending')):
        schedule(ws,seconds,state=state)
        assert not read().get('satellite_check',{}).get('next_attempt')
    schedule(ws,30,state='waiting',revision=body['version']+1)
    assert 'satellite_check' not in read()
    schedule(ws,30,state='waiting',revision=body['version'],binding='bad')
    assert 'satellite_check' not in read()
    _ok(client.put(grants,json=dict(body,bound=False)))
    assert 'satellite_check' not in read()

def test_original_h09_pair_arrives_in_same_camera_review(client,account,monkeypatch):
    from datetime import timezone
    from hashlib import sha256
    import json
    import os
    from pathlib import Path
    import pytest
    from generic_agents import models, media_monitor
    from tests import test_industry_video as video
    from tests.test_fire_hints import _shoot
    from tests.test_fire_review import _endpoint

    if not os.getenv('GA_H09_ZHANGZHOU'):
        pytest.skip('Requires archived Zhangzhou H09 segments')
    directory = Path(os.environ['GA_H09_ZHANGZHOU'])
    raw = (directory/'manifest.json').read_bytes()
    assert sha256(raw).hexdigest()=='9c7feefe0b4bf6ae89fa262e53c8b4e640d7edb724c31bd10373a7a9dd52dc56'
    files = json.loads(raw)['objects']
    at = datetime(2026,12,18,2,12,5,tzinfo=timezone.utc)

    class Clock:
        @staticmethod
        def now(tz):
            return at.astimezone(tz)

    def fetch(slot,seg,band):
        assert seg==3 and slot.date()==at.date()
        item, = [f for f in files if f['slot']==slot.strftime('%H%M') and int(f['band'])==band]
        data = (directory/Path(item['url']).name).read_bytes()
        assert sha256(data).hexdigest()==item['sha256']
        return data

    monkeypatch.setattr(models,'datetime',Clock)
    # Keep isolated reservation and acquisition clocks in the same historical window.
    monkeypatch.setattr(media_monitor,'clock',lambda db:at)
    monkeypatch.setattr(worker,'fetch',fetch)
    monkeypatch.setattr(video.video,'models',lambda:['a'*64,'b'*64])
    monkeypatch.setattr(video.worker,'models',video.video.models)
    point = dict(longitude=117.65,latitude=24.51)
    view = dict(**point,heading=0.,hfov=120.,range_m=2000.,obstruction='clear')
    for ws,url,current,_,sensor in video._station(client,account,fixed_view=view):
        grants,body = register(client,url,sensor,**point)
        assert worker.watch_once(ws)
        verify_job(ws)
        at = at.replace(minute=18,second=0)
        _shoot(ws,monkeypatch,13)
        path = _endpoint(url,current)
        frame, = _ok(client.get(path+'?view=hints'))['frames']
        query = path+'/hint/'+frame['id']+'/context'
        wait = _ok(client.get(query))
        assert wait['active'] and not wait['related']
        assert datetime.fromisoformat(wait['satellite_check']['next_attempt'])==at.replace(minute=22,second=5)
        at = at.replace(minute=22,second=4)
        assert not worker.watch_once(ws) and not _ok(client.get(query))['related']
        at += timedelta(seconds=1)
        assert worker.watch_once(ws)
        before = _ok(client.get(query))
        assert not before['related'] and not before['satellite_check'].get('next_attempt')
        verify_job(ws)
        engine().dispose()
        context = _ok(client.get(query))
        assert 'satellite_check' not in context
        row, = context['related']
        assert row['kind'] in ('thermal','gap')
        assert datetime.fromisoformat(row['at']).astimezone(timezone.utc).minute==12
        assert count(ws)==2 and not _ok(client.get(url+'/tasks'))['items']
        _ok(client.put(grants,json=dict(body,bound=False)))
        assert not _ok(client.get(query))['related']

def test_cloudy_pixel_does_not_end_automatic_review(client,station,lead,monkeypatch):  # noqa: F811
    from dataclasses import replace
    ws,url,_,_,sensor = station
    _,_,read,_ = lead
    register(client,url,sensor)
    simulate(monkeypatch)
    decode = worker.thermal_sample
    monkeypatch.setattr(worker,'thermal_sample',lambda *args:replace(decode(*args),cloud_masked=True))
    at = now()
    if at-worker._latest(at)>timedelta(minutes=17):
        at += timedelta(minutes=10)
    monkeypatch.setattr(worker,'now',lambda:at)
    due(ws)
    assert worker.watch_once(ws)
    verify_job(ws)
    when = schedule(ws)
    note = read()
    assert [v['kind'] for v in note['related']]==['gap']
    assert datetime.fromisoformat(note['satellite_check']['next_attempt'])==when
    assert not _ok(client.get(url+'/tasks'))['items']
