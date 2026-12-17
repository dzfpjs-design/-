"""Dispatch uses the actual confirmed incident point and fresh, authorized measurements."""
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.industry_camera import CameraView, coverage
from generic_agents.models import Audit
from tests.test_industry_flight import _requests_for
from tests.test_industry_observation import _ingest
from tests.test_industry_supplement import _dispatch
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish

VIEW = dict(longitude=115.314, latitude=26.2, heading=355, hfov=40, range_m=400, obstruction='clear')
NORTH = dict(lon=VIEW['longitude'], lat=VIEW['latitude'] + 0.002)


@pytest.mark.parametrize('change', [
    {'longitude':181}, {'latitude':-91}, {'heading':360}, {'hfov':0}, {'hfov':361},
    {'heading':True}, {'range_m':0}, {'range_m':100001}, {'obstruction':'yes'}, {'unexpected':'field'},
])
def test_camera_geometry_rejects_invalid_or_partial_input(change):
    with pytest.raises(ValidationError):
        CameraView.model_validate({**VIEW, **change})


def test_north_wrap_date_line_distance_and_uncertainty():
    assert coverage(None, NORTH)[0] == 'unknown'
    assert coverage(VIEW, None)[0] == 'unknown'
    assert coverage(VIEW, dict(lon=VIEW['longitude'], lat=VIEW['latitude']))[0] == 'unknown'
    assert coverage({**VIEW, 'obstruction':'blocked'}, NORTH)[0] == 'blocked'
    assert coverage({**VIEW, 'obstruction':'unknown'}, NORTH)[0] == 'unknown'
    assert coverage({**VIEW, 'heading':21}, NORTH)[0] == 'outside'
    assert coverage({**VIEW, 'heading':20}, NORTH)[0] == 'inside'
    assert coverage({**VIEW, 'range_m':200}, NORTH)[0] == 'outside'
    assert coverage({**VIEW, 'heading':180, 'hfov':360}, NORTH)[0] == 'inside'
    seam = {**VIEW, 'longitude':179.999, 'latitude':0, 'heading':90}
    assert coverage(seam, dict(lon=-179.999, lat=0))[0] == 'inside'


def place(client, path, revision=0, lat=NORTH['lat']):
    row = _ok(client.get(path))
    return _ok(client.post(path+'/place', json=dict(
        version=row['version'], revision=revision, request_id=str(uuid4()),
        latitude=lat, longitude=NORTH['lon'], reason='现场定位')))


def test_camera_geometry_is_optional_private_and_removable(client, account, monkeypatch):
    _, api, camera, _ = _dispatch(client, account, monkeypatch)
    listing = _ok(client.get(api))
    assert listing['supports_camera_view'] and all('camera_view' not in v for v in listing['grants'])
    sensor = next(g for g in listing['grants'] if g['source']=='sensor')
    assert client.put(api, json={**camera, 'source':'sensor', 'version':1, 'camera_view':VIEW}).status_code == 422
    assert client.put(api, json={**camera, 'camera_view':VIEW}).status_code == 409
    view = {k:v for k,v in VIEW.items() if k!='obstruction'}
    configured = _ok(client.put(api, json={**camera, 'version':1, 'camera_view':view}))
    assert configured['camera_view']['obstruction']=='unknown'
    engine().dispose()
    items = _ok(client.get(api))['grants']
    assert next(g for g in items if g['source']=='camera') == configured
    assert next(g for g in items if g['source']=='sensor') == sensor
    for version in [2,3]:
        updated = _ok(client.put(api, json={**camera, 'version':version, 'bound':version==3}))
        assert updated['camera_view']==configured['camera_view']
    cleared = _ok(client.put(api, json={**camera, 'version':4, 'camera_view':None}))
    assert 'camera_view' not in cleared
    with Session(engine()) as db:
        logs = db.scalars(select(Audit.data).where(Audit.action=='industry.observation.grant')).all()
        assert any(r['view_configured'] for r in logs)
        assert all('longitude' not in str(r) and 'latitude' not in str(r) for r in logs)


def test_current_point_and_visibility_outrank_newest_alarm_without_moving_a_device(client, account, monkeypatch):
    _, api, camera, task = _dispatch(client, account, monkeypatch)

    def advice():
        return _ok(client.get(task+'/aircraft'))['supplement']

    _ok(client.put(api, json={**camera,'version':1,'camera_view':VIEW}))
    _ingest(client, camera, {'smoke_probability':0.65}, age=0)
    without_place = advice()
    assert without_place['choice']=='aircraft'
    assert '位置尚未确认' in str(without_place['evidence'])
    place(client, task)
    for name, label, view in [
        ('blocked', '山口摄像头', {**VIEW,'obstruction':'blocked'}),
        ('outside', '山下摄像头', {**VIEW,'heading':120}),
    ]:
        source = publish(client, manifest('source', name=name, description=label,
            allowed_agent_roles=['perception'], execution={'adapter':'upload'},
            specification={'source_type':'camera','timezone':'UTC'}))
        other = {**camera,'source_id':source['id'],'camera_view':view}
        _ok(client.put(api,json=other))
        _ingest(client, other, {'smoke_probability':0.98}, age=0)
    selected = advice()
    assert selected['choice']=='camera'
    entry = selected['evidence'][0]
    assert entry['coverage']=='inside' and not entry['origin']
    assert '0.65' in entry['text'] and '222 米' in entry['basis']
    assert {e['coverage'] for e in selected['evidence'] if 'coverage' in e} == {'inside','blocked','outside'}
    assert '115.314' not in str(selected)
    engine().dispose()
    assert advice() == selected
    place(client, task, revision=1, lat=VIEW['latitude'] - 0.002)
    assert advice()['choice']=='aircraft'
    assert 'inside' not in str(advice())
    assert not _requests_for(task.rsplit('/', 1)[1])


def test_negative_outside_the_view_cannot_clear_an_alarm(client, account, monkeypatch):
    _, api, camera, task = _dispatch(client, account, monkeypatch)
    place(client, task)
    _ok(client.put(api, json={**camera, 'version':1, 'metric':'smoke_detected', 'threshold':None,
                              'camera_view':{**VIEW,'heading':180}}))
    _ingest(client, camera, {'smoke_detected':False}, age=0)
    evidence = _ok(client.get(task))['incident_evidence']['items']
    assert any(r['verdict']=='unknown' and '无法排除' in r['summary'] for r in evidence)
    assert any(r['triggered'] and r['verdict']=='alarm' for r in evidence)
    assert _ok(client.get(task+'/aircraft'))['supplement']['choice']=='aircraft'


def test_original_source_is_not_a_second_view_even_when_geometry_changes(client, account, monkeypatch):
    _, api, camera, task = _dispatch(client, account, monkeypatch, camera_first=True)
    place(client, task)
    _ok(client.put(api, json={**camera, 'version':1, 'camera_view':VIEW}))
    _ingest(client, camera, {'smoke_probability':0.97}, age=0)
    advice = _ok(client.get(task+'/aircraft'))['supplement']
    assert advice['choice']=='aircraft'
    original, = advice['evidence']
    assert original['origin'] and original['coverage']=='inside'

    source = publish(client, manifest('source', name='other_view', description='东侧摄像头',
        allowed_agent_roles=['perception'], execution={'adapter':'upload'},
        specification={'source_type':'camera','timezone':'UTC'}))
    different = {**camera, 'source_id':source['id'], 'camera_view':{**VIEW,'heading':12}}
    _ok(client.put(api,json=different))
    _ingest(client, different, {'smoke_probability':0.1}, age=0)
    plan = _ok(client.get(task+'/aircraft'))['supplement']
    assert plan['camera']=='东侧摄像头' and not plan['evidence'][0]['origin']
    assert '报告异常' not in plan['reason'] and '未达告警线' in plan['evidence'][0]['text']
    assert not _requests_for(task.rsplit('/', 1)[1])
