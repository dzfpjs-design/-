"""A case must show its own authorized AHI pixels, including after rotation."""
from datetime import timedelta
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_incident_infrared as case
from generic_agents.db import engine
from scripts import fire_h09_budget_data as source
from tests import test_fire_himawari as origin
from generic_agents.models import User, Membership, Workspace
from generic_agents.security import password_hash
from tests.test_industry_tasks import _operator
from tests.test_setup_trial import _ok


_RESTORE = case.transport.restore


def _link(path, key):
    return f'{path}/infrared/{key}'


def _entries(client, path):
    return [item for item in _ok(client.get(path))['incident_evidence']['items']
            if item.get('satellite_received_at')]


def _rotate(ws):
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(origin.Watch).filter_by(workspace_id=ws))
        watch.data = dict(watch.data, images=[])


@pytest.fixture
def responder(account):
    username, secret = 'ranger_'+uuid4().hex[:12], uuid4().hex
    with Session(engine()) as db, db.begin():
        user = User(username=username, password_hash=password_hash(secret))
        other = Workspace(name='相邻工作区')
        db.add_all([user, other])
        db.flush()
        db.add_all([Membership(user_id=user.id, workspace_id=account[2], role='operator'),
                    Membership(user_id=user.id, workspace_id=other.id, role='admin')])
        return user.id, (username, secret, account[2]), other.id


@pytest.fixture
def incident(client, monkeypatch, responder):
    if not os.getenv('GA_FIRE_H09_BUDGET'):
        pytest.skip('Requires pinned infrared products')
    root = Path(os.environ['GA_FIRE_H09_BUDGET'])
    manifest = source.verified_json(root/'segments.json', source.SOURCES)
    _, first, second = source.slots('2024-03-10T1540')
    point = dict(latitude=-36., longitude=148.)
    monkeypatch.setattr(origin, 'POINT', point)
    def capture(slot, segment, band, **kwargs):
        assert slot in (first,second) and segment == 9
        name, _ = source.segment(slot,band)
        data = (root/'hsd'/name).read_bytes()
        assert source.digest(data) == manifest[name]
        return data

    monkeypatch.setattr(origin.worker,'fetch',capture)
    monkeypatch.setattr(case.transport,'restore',capture)
    origin.freeze_scans(monkeypatch,(first+timedelta(minutes=13)).isoformat())
    from tests.test_forest_agent_journeys import _publish
    app, ws, sensor, url, body = origin.setup_watch(client,application=_publish(client,responder[0]))
    ids = []
    for slot in (first,second):
        origin.freeze_scans(monkeypatch,(slot+timedelta(minutes=13)).isoformat())
        assert origin.worker.watch_once(ws)
        with Session(engine()) as db:
            receipt = db.scalar(select(origin.Receipt).filter_by(workspace_id=ws, slot=slot))
            ids.append(receipt.observation_id)
            job = db.scalar(select(origin.Job.id).filter_by(workspace_id=ws, idempotency_key='extract:'+ids[-1]))
        assert origin.process_once(job, workspace_id=ws, deliver=False)
        engine().dispose()
        if slot == first:
            path = origin.place_fire(client, app, ws, sensor)
    assert [i['infrared']['key'] for i in _entries(client,path)] == ids[::-1]
    return app, ws, path, url, body, ids, capture


def test_original_pair_survives_cache_rotation_and_cannot_be_replaced(client, incident, monkeypatch):
    _, ws, path, url, body, (first, second), capture = incident
    endpoint = _link(path,second)
    token = _ok(client.get(path))['incident_evidence']['token']
    def forbidden(*args, **kwargs):
        raise AssertionError('Unexpected external request')
    monkeypatch.setattr(case.transport, 'restore', forbidden)
    response = client.get(endpoint)
    assert 'no-store' in response.headers['cache-control']
    data = _ok(response)
    assert data['current']['grid'][220] == [286.81,286.98]
    assert data['previous']['grid'][220] == [285.98,285.06]
    assert _ok(client.get(_link(path,first))) == dict(evidence=token,current=data['previous'],previous=None)
    assert client.get(_link(path, str(uuid4()))).status_code == 404
    _rotate(ws)
    engine().dispose()
    assert _ok(client.get(path))['incident_evidence']['token'] == token
    def wrong(slot,segment,band,*,deadline,expected):
        return capture(slot,segment,band) + b'X'
    monkeypatch.setattr(case.transport, 'restore', wrong)
    assert client.get(endpoint).status_code == 503
    def missing_prior(slot,segment,band,*,deadline,expected):
        if slot.minute == 30:
            raise case.transport.NotAvailable()
        return capture(slot,segment,band)
    monkeypatch.setattr(case.transport,'restore',missing_prior)
    assert _ok(client.get(endpoint)) == dict(data,previous=None)
    monkeypatch.setattr(case.transport,'restore',capture)
    assert _ok(client.get(endpoint)) == data
    assert _ok(client.get(path))['incident_evidence']['token'] == token
    assert origin.count(ws) == 2
    with Session(engine()) as db:
        assert not db.scalar(select(origin.Watch).filter_by(workspace_id=ws)).data['images']
    _ok(client.put(url,json=dict(body,version=1,bound=False)))
    monkeypatch.setattr(case.transport, 'restore', forbidden)
    assert not _entries(client,path)
    assert client.get(endpoint).status_code == 404


def test_operator_is_limited_to_case_and_workspace(client, incident, responder):
    _, ws, path, url, _, (first, second), _ = incident
    _operator(client,ws)
    assert client.get(_link(path,second)).status_code == 404
    _, (username, secret, _), foreign = responder
    _ok(client.post('/api/login', json=dict(username=username,password=secret)))
    assert client.get(url+'/himawari/'+second+'/images').status_code == 403
    assert _ok(client.get(_link(path,second)))['current']['grid'][220] == [286.81,286.98]
    assert client.get(_link(path.rsplit('/',1)[0]+'/'+str(uuid4()),first)).status_code == 404
    client.headers['X-Workspace-ID'] = foreign
    assert client.get(_link(path,second)).status_code in (403,404)


def test_access_revoked_during_restore(client, incident, monkeypatch):
    _, ws, path, _, _, (_, second), capture = incident
    _rotate(ws)
    def fetch(slot,segment,band,*,deadline,expected):
        if band == 7:
            with Session(engine()) as db, db.begin():
                db.scalar(select(origin.Watch).filter_by(workspace_id=ws)).enabled = False
        return capture(slot,segment,band)
    monkeypatch.setattr(case.transport,'restore',fetch)
    assert client.get(_link(path,second)).status_code == 404
    assert all('infrared' not in i for i in _entries(client,path))


@pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs Chromium and a production build')
def test_duty_ranger_can_reopen_original_images(client,incident,responder,monkeypatch,tmp_path):
    from tests.test_fire_himawari_browser import inspect_workspace
    app, ws, path, _, _, _, _ = incident
    token = _ok(client.get(path))['incident_evidence']['token']
    engine().dispose()
    inspect_workspace(app,responder[1],monkeypatch,tmp_path,'case-images')
    engine().dispose()
    assert _ok(client.get(path))['incident_evidence']['token'] == token
    assert origin.count(ws)==2


def test_native_grid_overrules_bounding_circle():
    from types import SimpleNamespace
    from generic_agents.fire_fusion import relate
    from generic_agents.fire_hsd import _footprint
    from generic_agents.fire_infrared import event_cell
    from generic_agents.fire_thermal import distance_m
    pixel, (lat, lon), radius = _footprint(24.51,117.65)
    # This point is 1,183 m from the centre, inside a 1,867 m
    # circumscribing circle but east of the actual native pixel.
    offset = dict(lat=24.512514, lon=117.659021)
    assert distance_m(lat,lon,*offset.values()) < radius
    assert event_cell(pixel,offset) == 221
    assert event_cell(pixel,None) is None
    assert event_cell(pixel,dict(lat=-36.,lon=148.)) == -1
    assert event_cell(pixel,dict(lat=0.,lon=-35.)) == -1
    stamp = origin.now()
    task = SimpleNamespace(created_at=stamp)
    def reading():
        return dict(observed_at=stamp.isoformat(),context=dict(kind='thermal',lat=lat,lon=lon,
                    radius=radius,anomaly=True,persistent=True,text='连续三次热异常'))
    for follow in (False,True):
        near, inside = reading(), reading()
        relate(near,offset,task,native_pixel=pixel,followup=follow)
        assert '不在同一像元' in near['summary'] and 'context_alert' not in near
        assert 'persistent' not in near and 'thermal_followup' not in near
        relate(inside,dict(lat=24.51,lon=117.65),task,native_pixel=pixel,followup=follow)
        assert inside['context_alert'] and inside['persistent']
        assert bool(inside.get('thermal_followup')) == follow


def test_correcting_location_moves_event_without_changing_original_grid(
        client, incident, responder, monkeypatch, tmp_path):
    app, _, path, _, _, (_,second), _ = incident
    old = _ok(client.get(path))
    assert all(item['infrared']['event_cell']==220 for item in _entries(client,path))
    measured = _ok(client.get(_link(path,second)))
    _ok(client.post(path+'/place',json=dict(latitude=-35.996314, longitude=148.021589,
        version=old['version'],revision=1,request_id=str(uuid4()),reason='现场复核定位')))
    engine().dispose()
    updated = _ok(client.get(path))
    assert old['incident_evidence']['token'] != updated['incident_evidence']['token']
    rows = _entries(client,path)
    assert len(rows)==2
    assert all(item['infrared']['event_cell']==221 and '不在同一像元' in item['summary'] for item in rows)
    assert _ok(client.get(_link(path,second))) == dict(measured,evidence=updated['incident_evidence']['token'])
    if os.getenv('GA_PLAYWRIGHT_PYTHON'):
        from tests.test_fire_himawari_browser import inspect_workspace
        inspect_workspace(app,responder[1],monkeypatch,tmp_path,'case-adjacent')


def test_human_review_and_closed_case_restore_exact_evidence(
        client,incident,responder,monkeypatch,tmp_path):
    from fastapi.testclient import TestClient
    from generic_agents.api import app as api
    from generic_agents import models
    from datetime import datetime
    from tests.test_industry_tasks import _post
    app, ws, path, url, body, (_, second), _ = incident
    _, (name, secret, _), _ = responder
    original = _ok(client.get(_link(path,second)))
    with TestClient(api) as ranger:
        # The database checks session expiry against its real clock on writes.
        with monkeypatch.context() as realtime:
            realtime.setattr(models,'datetime',datetime)
            login = _ok(ranger.post('/api/login',json=dict(username=name,password=secret)))
        ranger.headers.update({'X-CSRF-Token':login['csrf_token'],'X-Workspace-ID':ws})
        def advance(stage, note, **values):
            row = _ok(client.get(path))
            actor = client if row['can_handle'] else ranger
            assert row['coordination']['stage'] == stage
            if row['status'] == 'pending':
                _post(actor,path,row,'accept')
                row = _ok(actor.get(path))
            if stage=='decide' or row['incident_evidence'].get('fire'):
                values['evidence_token'] = row['incident_evidence']['token']
            return _post(actor,path,row,'advance',note=note,**values)
        advance('intake','收到警情，核实监测位置。')
        advance('dispatch','安排巡护人员核查。')
        assert origin.process_app(ws,app['id'])
        # The original concentration expired before the second scan. Satellite
        # context cannot replace the required follow-up sensor measurement.
        assert _ok(ranger.get(path))['coordination']['stage']=='observe'
        sensor, = [g for g in _ok(client.get(url))['grants'] if g['source']=='sensor']
        origin._ingest(client, sensor, dict(smoke_concentration=15))
        assert origin.process_app(ws,app['id'])
        advance('field','巡护人员在现场排除烟雾。',findings={'field':'clear'})
        assert origin.process_app(ws,app['id']) and origin.process_app(ws,app['id'])
        assert advance('decide','核对两次卫星影像和现场反馈，确认排除。',fire_action='exclude')['status']=='completed'
        before = _ok(ranger.get(path))['incident_evidence']
        assert not before['changed']
        _rotate(ws)
        origin.freeze_scans(monkeypatch,'2024-03-10T17:00:00+00:00')
        engine().dispose()
        assert _ok(ranger.get(path))['incident_evidence']['token']==before['token']
        assert _ok(ranger.get(_link(path,second)))==dict(original,evidence=before['token'])
        assert client.get(url+'/himawari/'+second+'/images').status_code == 404
        if os.getenv('GA_PLAYWRIGHT_PYTHON'):
            from tests.test_fire_himawari_browser import inspect_workspace
            if os.getenv('GA_HIMAWARI_CURRENT')=='1':
                monkeypatch.setattr(case.transport,'restore',_RESTORE)
                monkeypatch.setattr(case.transport,'_ARCHIVE_CACHE',case.transport.OrderedDict())
            inspect_workspace(app,responder[1],monkeypatch,tmp_path,'case-closed')
            if os.getenv('GA_HIMAWARI_CURRENT')=='1':
                assert len(case.transport._ARCHIVE_CACHE)==4
            assert _ok(ranger.get(path))['incident_evidence']['token']==before['token']
        _ok(client.put(url,json=dict(body,version=1,bound=False)))
        assert ranger.get(_link(path,second)).status_code == 404
        assert not _entries(ranger,path)


@pytest.mark.skipif(os.getenv('GA_HIMAWARI_CURRENT')!='1', reason='Explicit NOAA archive read')
def test_noaa_reopens_exact_case_pair_from_original_public_products(client,incident,monkeypatch):
    _, ws, path, _, _, (_,second), _ = incident
    url = _link(path,second)
    target = _ok(client.get(url))
    assert target['previous'] and target['current']
    _rotate(ws)
    engine().dispose()
    monkeypatch.setattr(case.transport,'restore',_RESTORE)
    monkeypatch.setattr(case.transport,'_ARCHIVE_CACHE',case.transport.OrderedDict())
    assert _ok(client.get(url)) == target
    assert len(case.transport._ARCHIVE_CACHE) == 4 and origin.count(ws)==2
