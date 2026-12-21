"""Exercise the normal observation pipeline against a disposable PostgreSQL workspace."""
from datetime import datetime, timedelta
import os
from uuid import uuid4

import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from generic_agents import industry_himawari_worker as worker
from generic_agents.db import engine
from generic_agents.fire_thermal import ThermalSample
from generic_agents.industry_himawari import HimawariWatch as Watch, HimawariReceipt as Receipt
from generic_agents.industry_worker import cycle, process_app
from generic_agents.models import Job, Observation, now
from generic_agents.worker import process_once
from tests.test_industry_automation import smoke_app
from tests.test_industry_observation import _sources, _ingest
from tests.test_industry_preview import URL
from tests.test_setup_trial import _ok

POINT = dict(longitude=117.65, latitude=24.51)


def setup_watch(client, *, application=None):
    app = application or smoke_app(client)
    p, url, sensor, _ = _sources(client, app)
    assert _ok(client.get(url))['himawari_pair'] is None
    pair = _ok(client.post(url+'/himawari'))
    assert pair == _ok(client.post(url+'/himawari')) == _ok(client.get(url))['himawari_pair']
    body = {**sensor, **pair, 'source':'satellite', 'metric':'thermal_anomaly',
            'threshold':None, 'himawari':POINT, 'max_age_seconds':1800}
    assert client.put(url, json={**body, 'max_age_seconds':1199}).status_code == 422
    assert client.put(url, json={**body, 'himawari':dict(POINT, longitude=0)}).status_code == 422
    assert client.put(url, json={**body, 'extractor_id':sensor['extractor_id']}).status_code == 422
    _ok(client.put(url, json=body))
    _ok(client.put(url, json=sensor))
    return app, p.workspace_id, sensor, url, body


def status(client, url):
    data = _ok(client.get(url))
    return next(row['himawari_status'] for row in data['grants'] if row.get('himawari'))


def count(ws):
    with Session(engine()) as db:
        return db.scalar(select(func.count()).select_from(Receipt).filter_by(workspace_id=ws))


def due(ws):
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Watch).filter_by(workspace_id=ws))
        row.due = worker.now() - timedelta(seconds=1)


def verify_job(ws):
    with Session(engine()) as db:
        receipt = db.scalar(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot.desc()))
        assert receipt and receipt.data['segment'] == 3
        assert receipt.data['b07_sha256'] != receipt.data['b13_sha256']
        obs = db.get(Observation, receipt.observation_id)
        attrs = obs.data['attributes']
        job = db.scalar(select(Job.id).filter_by(workspace_id=ws, idempotency_key='extract:'+obs.id))
    assert process_once(job, workspace_id=ws, deliver=False)
    engine().dispose()
    return attrs


def simulate(monkeypatch):
    def sample(b07, b13, slot, satellite, lat, lon):
        assert b07 == b'7' and b13 == b'13'
        stamp = slot + timedelta(minutes=3)
        from generic_agents.fire_hsd import _footprint
        (x,y), center, radius = _footprint(lat,lon)
        grid = {(i,j):(289.,288.) for i in range(x-10,x+11) for j in range(y-10,y+11)}
        grid[x,y] = (370.,294.)
        return ThermalSample(satellite, (x,y), stamp, stamp, *center, radius, grid)
    monkeypatch.setattr(worker, 'fetch', lambda slot, seg, band: str(band).encode())
    monkeypatch.setattr(worker, 'thermal_sample', sample)


def place_fire(client, app, ws, sensor):
    path = URL+'/'+app['id']+'/tasks'
    assert _ok(client.get(path))['items'] == []
    _ingest(client, sensor, dict(smoke_concentration=92))
    assert process_app(ws, app['id'])
    row, = _ok(client.get(path))['items']
    path += '/'+row['id']
    row = _ok(client.get(path))
    _ok(client.post(path+'/place',json=dict(POINT, version=row['version'], revision=0,
        request_id=str(uuid4()),reason='现场定位')))
    return path


def test_unavailable_band_expired_lease_and_revoke_in_flight(client, monkeypatch):
    _, ws, _, url, body = setup_watch(client)
    original = worker._claim(ws)
    assert original and not worker.watch_once(ws) and not worker.watch_once(str(uuid4()))
    due(ws)
    simulate(monkeypatch)
    calls = []
    def fetch(slot, segment, band):
        calls.append(band)
        if band == 13:
            raise worker.NotAvailable()
        return b'7'
    monkeypatch.setattr(worker, 'fetch', fetch)
    assert worker.watch_once(ws) and count(ws) == 0 and calls == [7, 13]
    assert not worker.watch_once(ws)
    assert status(client, url)['state'] == 'waiting'
    due(ws)
    monkeypatch.setattr(worker, 'fetch', lambda *args: (_ for _ in ()).throw(TimeoutError()))
    assert worker.watch_once(ws) and status(client, url)['state'] == 'retry'
    due(ws)
    def cancel(slot, seg, band):
        assert band == 7
        _ok(client.put(url, json=dict(body, version=1, bound=False)))
        return b'7'
    monkeypatch.setattr(worker, 'fetch', cancel)
    assert worker.watch_once(ws) and count(ws) == 0
    assert status(client, url)['state'] == 'stopped'
    assert not worker.watch_once(ws)
    _ok(client.put(url, json=dict(body, version=2)))
    assert datetime.fromisoformat(status(client,url)['next_attempt']) > now() + timedelta(minutes=12)
    assert not worker.watch_once(ws)


def freeze_scans(monkeypatch, instant="2024-12-25T16:14:00+00:00"):
    """Pin only synthetic acquisitions. Keep Zhangzhou geometry and solar masks intact."""
    from generic_agents import models

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(instant).astimezone(tz)

    monkeypatch.setattr(models, 'datetime', Clock)


def test_twilight_cannot_form_a_three_scan_alert(client, monkeypatch):
    freeze_scans(monkeypatch, "2024-12-25T09:54:00+00:00")
    _, ws, _, _, _ = setup_watch(client)
    simulate(monkeypatch)
    slot = worker._latest(now())
    monkeypatch.setattr(worker, 'now', lambda: at)
    for i in (2, 1, 0):
        at = slot + timedelta(minutes=13 - 10*i)
        due(ws)
        assert worker.watch_once(ws)
        result = verify_job(ws)
        assert result['quality'] == 'twilight' and result['consecutive'] == 0
        assert not result['persistent'] and not result.get('anomaly')


def test_series_restart_gap_and_stale(client, monkeypatch):
    freeze_scans(monkeypatch)
    _, ws, _, url, _ = setup_watch(client)
    simulate(monkeypatch)
    initial = worker._latest(now()) + timedelta(minutes=13)
    t = initial
    monkeypatch.setattr(worker, 'now', lambda:t)
    due(ws)
    for offset, consecutive in [(0,1),(1,2),(2,3),(4,1)]:
        t = initial + timedelta(minutes=offset*10)
        assert worker.watch_once(ws)
        attrs = verify_job(ws)
        assert attrs['consecutive'] == consecutive
        assert attrs['persistent'] == (consecutive >= 3)
        due(ws)
        assert not worker.watch_once(ws)
    t += timedelta(minutes=10)
    def late(slot, seg, band):
        nonlocal t
        if band == 13:
            t += timedelta(seconds=90)
        return str(band).encode()
    t = worker._latest(t) + timedelta(minutes=22)
    monkeypatch.setattr(worker, 'fetch', late)
    assert worker.watch_once(ws)
    assert count(ws) == 4 and status(client,url)['state'] == 'delayed'


@pytest.mark.skipif(os.getenv('GA_HIMAWARI_CURRENT') != '1', reason='Explicit current NOAA network test')
def test_current_noaa_to_workbench(client, account, monkeypatch, tmp_path):
    from time import monotonic, sleep
    app, ws, sensor, url, body = setup_watch(client)
    # Publication of B07 and B13 need not coincide. Keep the same grant and
    # observe the normal retry schedule, without turning the clock forward.
    # Allow the next ten-minute scan if the current one is missing altogether.
    deadline = monotonic()+730
    for attempt in range(14):
        cycle(ws, once=True)
        state = status(client, url)
        if state['state'] not in ('waiting','retry') or attempt==13:
            break
        assert count(ws)==0
        delay = max(0.,(datetime.fromisoformat(state['next_attempt'])-now()).total_seconds())+.1
        if monotonic()+delay > deadline:
            break
        print('H09',state['state'],'retry in',round(delay,1),flush=True)
        sleep(delay)
    assert state['state'] == 'pending', state
    attrs = verify_job(ws)
    assert status(client,url)['state'] == 'processed'
    assert attrs['satellite']=='Himawari-9'
    if attrs['quality'] != 'missing':
        key = status(client,url)['infrared']
        images = _ok(client.get(f'{url}/himawari/{key}/images'))
        assert images['previous'] is None and images['current']['observed_at'] == attrs['observed_at']
        for a, b in zip(images['current']['grid'][220], (attrs['bt07_k'],attrs['bt13_k']), strict=True):
            assert abs(a-b) < .006
    assert attrs['quality'] and abs(attrs['latitude']-POINT['latitude']) < .03
    assert 'observed_at' in attrs and state['observed_at']==attrs['observed_at']
    assert not process_app(ws, app['id'])
    path = place_fire(client,app,ws,sensor)
    engine().dispose()
    evidence = _ok(client.get(path))['incident_evidence']
    print('Actual H09', state['observed_at'], state['received_at'], attrs['quality'],
          attrs.get('bt07_k'), attrs.get('bt13_k'), len(evidence['items']))
    found = [i for i in evidence['items'] if '卫星热红外' in i['source']]
    if found:
        assert found[0]['satellite_received_at'] == state['received_at']
    else:
        assert abs(now()-datetime.fromisoformat(state['observed_at'])) >= timedelta(minutes=15)
    if os.getenv('GA_PLAYWRIGHT_PYTHON'):
        from tests.test_fire_himawari_browser import inspect_workspace
        inspect_workspace(app, account, monkeypatch, tmp_path, 'current' if found else 'current-source')
    _ok(client.put(url, json=dict(body, version=1, bound=False)))
    assert not any('卫星热红外' in i['source'] for i in _ok(client.get(path))['incident_evidence']['items'])
    assert count(ws) == 1


def test_third_scan_loses_support_when_first_review_rejected(client,monkeypatch):
    from generic_agents.services import as_dict
    freeze_scans(monkeypatch)
    app, ws, sensor, url, body = setup_watch(client)
    simulate(monkeypatch)
    slot = now().replace(second=0,microsecond=0) - timedelta(minutes=11)
    slot = slot.replace(minute=slot.minute//10*10)
    # Use a recent test-only triad. Never send a file or a time to a live API.
    t = slot + timedelta(minutes=13)
    monkeypatch.setattr(worker, 'now', lambda:t)
    for i in (2,1,0):
        t = slot + timedelta(minutes=13 - 10*i)
        due(ws)
        assert worker.watch_once(ws)
        result = verify_job(ws)
        assert result['consecutive'] == 3-i
    with Session(engine()) as db:
        first = db.scalar(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot))
        obs = as_dict(db.get(Observation,first.observation_id))
    assert '连续' in status(client,url)['summary']
    _ok(client.post('/api/observations/'+obs['id']+'/verify', json=dict(
        decision='rejected',expected_version=obs['version'], reason='首时次资料复核未通过')))
    assert '待复测' in status(client,url)['summary']
    with Session(engine()) as db, db.begin():
        last = db.scalar(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot.desc()))
        last.data = dict(last.data, b13_sha256='f'*64)
    assert status(client,url)['state'] == 'invalid'
    path = place_fire(client,app,ws,sensor)
    assert '卫星热异常' not in _ok(client.get(path))['incident_evidence']['fusion']['sources']
    forged = dict(source_id=body['source_id'], entity_id=body['entity_id'], extractor_id=body['extractor_id'],
        startup_mode='automatic',observed_at=now().isoformat(),source_record_id=str(uuid4()),
        business_day=now().date().isoformat(), attributes=result)
    assert client.post('/api/observations',json=forged).status_code == 409
    assert client.post('/api/observations',json={**forged, 'source_id':sensor['source_id'],
        'source_record_id':'ahi9:live:v1:handmade'}).status_code == 409


def test_bad_pair_pause_and_recovery_use_new_authority(client, monkeypatch):
    from generic_agents.industry_automation import IndustryAutomation
    from generic_agents.fire_hsd import thermal_sample
    app, ws, _, url, body = setup_watch(client)
    calls = []
    def fetch(slot, seg, band):
        calls.append(band)
        return b'corrupt'
    monkeypatch.setattr(worker, 'fetch', fetch)
    assert worker.thermal_sample is thermal_sample
    assert worker.watch_once(ws) and calls == [7,13] and count(ws) == 0
    assert status(client,url)['state'] == 'invalid'
    def toggle(enabled):
        with Session(engine()) as db, db.begin():
            db.scalar(select(IndustryAutomation).filter_by(app_id=app['id'])).enabled = enabled
    toggle(False)
    due(ws)
    assert worker.watch_once(ws) and calls == [7,13] and status(client,url)['state']=='blocked'
    toggle(True)
    simulate(monkeypatch)
    due(ws)
    assert worker.watch_once(ws) and count(ws)==1
    verify_job(ws)
    assert status(client,url)['state'] == 'processed'
    _ok(client.put(url,json=dict(body,version=1,himawari=dict(POINT,longitude=117.75))))
    assert 'observed_at' not in status(client,url)
    due(ws)
    assert worker.watch_once(ws) and count(ws)==1
    assert status(client,url)['state']=='delayed'


def test_empty_forest_site_to_validated_satellite_observation(client, account, monkeypatch):
    from fastapi.testclient import TestClient
    from generic_agents.api import app as platform
    from tests.test_industry_tasks import _operator
    app = smoke_app(client)
    base = URL + '/' + app['id'] + '/observation-grants'
    sites = base + '/monitoring-objects'
    info = _ok(client.get(base))
    assert not any(info[k] for k in ('sources', 'extractors','entities','grants'))
    with TestClient(platform) as other:
        _operator(other, account[2])
        assert other.post(sites,json={'name':'东区'}).status_code == 403
        assert other.post(base+'/himawari').status_code == 403
    assert client.post(sites,json={'name':' '}).status_code == 422
    assert client.post(sites,json={'name':'东区','external_id':'1'}).status_code == 422
    site = _ok(client.post(sites,json={'name':' 东区 '}))
    assert site['name'] == '东区'
    assert client.post(sites,json={'name':'东区'}).status_code == 409
    pair = _ok(client.post(base+'/himawari'))
    engine().dispose()
    assert _ok(client.get(base))['entities'] == [site]
    body = dict(pair,entity_id=site['id'],source='satellite',metric='thermal_anomaly',
        max_age_seconds=1800,bound=True,version=0)
    assert client.put(base,json=body).status_code == 422
    _ok(client.put(base,json=dict(body,himawari=POINT)))
    simulate(monkeypatch)
    assert worker.watch_once(account[2])
    assert verify_job(account[2])['satellite']=='Himawari-9'
    assert status(client,base)['state']=='processed'
