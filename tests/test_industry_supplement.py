"""An assigned dispatcher sees only authorized, recent evidence. No implicit flight."""
from sqlalchemy import select
from sqlalchemy.orm import Session
from generic_agents.db import engine
from generic_agents.models import Acquisition
from tests.test_industry_automation import smoke_app
from tests.test_industry_flight import _install, _requests_for
from tests.test_industry_multisource import _camera
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _post
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish


def _dispatch(client, account, monkeypatch, *, camera_first=False):
    app = smoke_app(client)
    p, api, sensor, _ = _sources(client, app)
    camera = _camera(client, sensor)
    for grant in (sensor, camera):
        _ok(client.put(api, json=grant))
    base = URL + '/' + app['id'] + '/tasks'
    provider = _install(client, account, base, monkeypatch)
    if camera_first:
        _ingest(client, camera, {'smoke_probability': 0.86}, age=0, scoped=True)
    else:
        _ingest(client, sensor, {'smoke_concentration': 85}, scoped=True)
    row, = _ok(client.get(base))['items']
    task = base + '/' + row['id']
    row = _post(client, task, row, 'accept')
    _post(client, task, row, 'advance', note='值班员已签收')
    row = _ok(client.get(task))
    assert row['coordination']['stage'] == 'dispatch'
    assert client.get(task + '/aircraft').status_code == 409
    _post(client, task, row, 'accept')
    return provider, api, camera, task


def test_recent_second_camera_is_preferred_and_revocation_takes_effect(client, account, monkeypatch):
    provider, api, camera, task = _dispatch(client, account, monkeypatch)
    def recommendation():
        return _ok(client.get(task + '/aircraft'))['supplement']
    assert recommendation()['choice']=='aircraft'
    _ingest(client, camera, {'smoke_probability':0.92}, age=215)
    _ingest(client, camera, {'smoke_probability':0.95, 'public':True})
    _ingest(client, camera, {'smoke_probability':0.85, 'simulation':True})
    assert recommendation()['choice']=='aircraft'
    _ingest(client, camera, {'smoke_probability':0.09}, age=0)
    assert recommendation()['choice']=='aircraft'
    assert '未达告警线' in str(recommendation()['evidence'])
    source = publish(client, manifest('source',name='second_image',description='林班西侧摄像头',
        allowed_agent_roles=['perception'], execution={'adapter':'upload'},
        specification={'source_type':'camera','timezone':'UTC'}))
    other = {**camera,'source_id':source['id']}
    _ok(client.put(api,json=other))
    _ingest(client, other, {'smoke_probability':0.85}, age=0)
    plan=recommendation()
    assert plan['choice']=='camera' and plan['camera']=='林班西侧摄像头'
    assert '0.85' in str(plan['evidence']) and plan['reason']
    engine().dispose()
    assert recommendation()==plan
    _ok(client.put(api,json={**other,'bound':False,'version':1}))
    assert recommendation()['choice']=='aircraft'
    provider.offline=True
    assert recommendation()['choice']=='field'
    assert not _requests_for(task.rsplit('/',1)[1])
    with Session(engine()) as db:
        assert db.scalar(select(Acquisition.id)) is None


def test_disabled_automation_removes_dispatch_advice(client,account,monkeypatch):
    _,api,camera,task=_dispatch(client,account,monkeypatch)
    _ingest(client,camera,{'smoke_probability':0.9})
    _ok(client.post(api.removesuffix('/observation-grants')+'/automation',json={'enabled':False,'revision':1}))
    assert 'supplement' not in _ok(client.get(task+'/aircraft'))


def test_original_camera_cannot_corroborate_its_own_alarm(client, account, monkeypatch):
    _, _, camera, task = _dispatch(client, account, monkeypatch, camera_first=True)
    _ingest(client, camera, {'smoke_probability': 0.98}, age=0)
    advice = _ok(client.get(task + '/aircraft'))['supplement']
    assert advice['choice'] == 'aircraft'
    assert '0.98' in str(advice['evidence'])
    assert not _requests_for(task.rsplit('/', 1)[1])


def test_camera_release_is_not_a_new_view_and_free_text_stays_private(client, account, monkeypatch):
    _, api, camera, task = _dispatch(client, account, monkeypatch, camera_first=True)
    source = publish(client, manifest('source', name='image_scores', version='2.0.0',
        description='东坡 密码 abc123', allowed_agent_roles=['perception'], execution={'adapter': 'upload'},
        specification={'source_type': 'camera', 'timezone': 'UTC'}))
    updated = {**camera, 'source_id': source['id']}
    _ok(client.put(api, json=updated))
    _ingest(client, updated, {'smoke_probability': 0.89}, age=0)
    response = _ok(client.get(task + '/aircraft'))
    assert response['version'] == _ok(client.get(task))['version']
    assert 0 < response['refresh_seconds'] <= 30
    assert response['supplement']['choice'] == 'aircraft'
    assert len(response['supplement']['evidence']) == 1
    assert 'abc123' not in str(response) and '0.89' in str(response)


def test_previous_flight_request_stays_visible_even_with_camera_and_no_receipt(client, account, monkeypatch):
    provider, _, camera, task = _dispatch(client, account, monkeypatch)
    endpoint = task + '/aircraft'
    row = _ok(client.get(task))
    _ok(client.post(endpoint, json=_command(row, 'plan')))
    _ingest(client, camera, {'smoke_probability': 0.75}, age=0)
    assert _ok(client.get(endpoint))['supplement']['choice'] == 'pending'
    provider.offline = True
    unavailable = _ok(client.get(endpoint))
    assert not unavailable['available'] and not unavailable['actions']
    assert unavailable['supplement']['choice'] == 'pending'
    assert '无法确认' in unavailable['supplement']['reason']
    assert _requests_for(row['id']) == 1
