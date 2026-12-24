"""Controlled readings and a local aircraft service exercise one persisted emergency.

The values exercise incident coordination. No live flight, field measurement or
independent fire detection is claimed.
"""
from uuid import uuid4

import pytest

from generic_agents.db import engine
from generic_agents.industry_worker import process_app
from generic_agents.models import now
from tests.test_fire_fusion import _context_grant, _hotspot
from tests.test_industry_aircraft_gateway import site  # noqa: F401
from tests.test_industry_camera_views import VIEW, place
from tests.test_industry_flight_routes import _fire_app, action, feed, routes  # noqa: F401
from tests.test_industry_multisource import _camera
from tests.test_industry_observation import _ingest
from tests.test_industry_tasks import _command, _post
from tests.test_setup_trial import _ok


_GROUND = {'烟雾传感器', '摄像头', '卫星热异常'}


def _sources(client, root):
    grants = root + '/observation-grants'
    sensor, = _ok(client.get(grants))['grants']
    assert sensor['bound'] and sensor['metric'] == 'smoke_concentration'
    seed = dict(entity_id=sensor['entity_id'], bound=True, version=0)
    camera = dict(_camera(client, seed), camera_view=VIEW, max_age_seconds=300)
    thermal = _context_grant(client, seed, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    weather = _context_grant(client, seed, 'weather', 'sensor', 'fire_weather', 'wind_m_s')
    for spec in (camera, thermal, weather):
        assert _ok(client.put(grants, json=spec))['available']
    _ingest(client, weather, dict(wind_m_s=9, humidity_pct=30, rain_mm=0), age=0)
    _ingest(client, thermal, _hotspot(now()), age=0)
    _ingest(client, camera, dict(smoke_probability=.93), age=0, scoped=True)


def _fly(client, routes):
    machine, path, _, service = routes

    def send(kind):
        _ok(machine.post(service + '/conditions', json=feed()))
        cmd = action(client, path, kind)
        _ok(client.post(path + '/aircraft', json=cmd))
        packet = _ok(machine.post(service + '/receive'))
        assert packet['request_id'] == cmd['request_id'] and packet['action'] == kind
        assert packet['task_id'] == path.rsplit('/', 1)[1]
        return packet

    plan = send('plan')
    receipt = service + '/receipt'
    planned = dict(request_id=plan['request_id'], task_id=plan['task_id'], device_id='DOCK-1',
                   status='planned', route_digest=plan['route_digest'], plan=plan['route']['plan'],
                   evidence_digest='1' * 64)
    _ok(machine.post(receipt, json=planned))
    flying = dict(planned, status='flying', plan=None, request_id=send('start')['request_id'],
                  evidence_digest='2' * 64)
    _ok(machine.post(receipt, json=flying))
    return dict(flying, status='landed', grounded=True, finding='alarm', evidence_digest='3' * 64)


def _origin(row):
    token = (row.get('object_record') or {}).get('origin_token')
    return {'origin_token': token} if token else {}


def _assert_evidence(evidence, sources):
    assert evidence['fusion']['sources'] == sorted(sources)
    cards = {c['name']:c for c in evidence['fusion']['channels']}
    assert set(cards)=={'摄像头','烟感','卫星','气象','现场'}|({'无人机'} if '无人机' in sources else set())
    assert cards['现场']['label']=='未见异常' and cards['气象']['tone']=='context'
    assert cards['气象']['label']=='低湿或风大'
    assert {k for k,v in cards.items() if v['tone']=='support'}==(
        {'摄像头','烟感','卫星'}|({'无人机'} if '无人机' in sources else set()))
    assert sorted(i for c in cards.values() for i in c['items'])==list(range(len(evidence['items'])))
    assert [evidence['items'][i]['use'] for i in cards['气象']['items']]==['气象参考']
    assert any('低湿' in r for r in evidence['fusion']['reasons'])
    weather, = [v for v in evidence['items'] if v.get('use') == '气象参考']
    assert not weather['triggered'] and weather['verdict'] == 'unknown'
    heat, = [v for v in evidence['items'] if v.get('use') == '热源线索']
    assert not heat['triggered'] and '足迹半径' in heat['summary']
    assert len(evidence['items']) == 4
    assert sum(v['triggered'] for v in evidence['items']) == 2


def open_joint_incident(client, routes):
    """Return the signed decision task after conflicting ground and flight reports."""
    machine, path, manage, service = routes
    root = manage.rsplit('/', 1)[0]
    workspace = _ok(client.get('/api/me'))['workspace_id']
    app = root.rsplit('/', 1)[1]

    def sign(stage):
        row = _ok(client.get(path))
        assert row['coordination']['stage'] == stage
        if row['status'] == 'pending':
            _post(client, path, row, 'accept')
            return _ok(client.get(path))
        return row

    place(client, path)
    _sources(client, root)
    task, = _ok(client.get(root + '/tasks'))['items']
    assert task['urgent'] and path.endswith('/' + task['id'])
    landed = _fly(client, routes)
    dispatch = sign('dispatch')
    _post(client, path, dispatch, 'advance', note='地面与空中同步核查', continue_field=True,
          **_origin(dispatch))
    assert process_app(workspace, app)
    field = sign('field')
    _post(client, path, field, 'advance', note='现场未见烟雾', findings={'field': 'clear'},
          **_origin(field))
    assert process_app(workspace, app) and process_app(workspace, app)
    before = sign('decide')['incident_evidence']
    _assert_evidence(before, _GROUND)
    assert before['conflict'] and before['fusion']['conflict']
    receipt = service + '/receipt'
    for _ in range(2):
        _ok(machine.post(receipt, json=landed))
    _ok(machine.post(receipt, json=dict(landed, status='ended', finding=None, evidence_digest='4' * 64)))
    _ok(client.post(path + '/aircraft/reconcile', json={}))
    token = _ok(client.get(path))['incident_evidence']['token']
    assert token != before['token']
    engine().dispose()
    current = _ok(client.get(path))['incident_evidence']
    assert current['token'] == token
    _assert_evidence(current, _GROUND | {'无人机'})
    assert current['conflict'] and current['fusion']['conflict']
    assert 'exclude' not in current['fire']['choices'] and 'recheck' in current['fire']['choices']
    return path


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
def test_delayed_flight_is_a_followup_not_intake_corroboration(client,routes,site):
    from tests.test_fire_fusion import _age_case
    machine,path,_,service = routes
    place(client,path)
    landing = _fly(client,routes)
    _age_case(path,minutes=34)
    _ok(machine.post(service+'/receipt',json=landing))
    engine().dispose()
    current = _ok(client.get(path))['incident_evidence']
    fusion = current['fusion']
    assert '无人机' not in fusion['sources']
    card, = [c for c in fusion['channels'] if c['name']=='无人机']
    assert card['tone']=='check' and card['label']=='后续异常'
    assert card['reports'][0]['at'] and any('距接警已满 15 分钟' in r for r in fusion['reasons'])
    assert '多类观测' not in fusion['title']


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
def test_one_incident_rejects_a_stale_decision_after_flight_revocation(client, routes, site):  # noqa: F811
    path = open_joint_incident(client, routes)
    row = _ok(client.get(path))
    token = row['incident_evidence']['token']
    reject = _command(row, 'advance', note='据现场反馈排除', fire_action='exclude',
                      evidence_token=token, **_origin(row))
    assert client.post(path, json=reject).status_code == 409
    revoke = dict(request_id=str(uuid4()), revision=1, enabled=False, release_id=site[3]['release_id'])
    _ok(client.post(routes[2], json=revoke))
    engine().dispose()
    updated = _ok(client.get(path))
    current = updated['incident_evidence']
    _assert_evidence(current, _GROUND)
    assert current['token'] != token and current['fusion']['conflict']
    assert 'exclude' not in current['fire']['choices'] and 'recheck' in current['fire']['choices']
    # A current step and task version isolate the rejected *evidence* token.
    review = _command(updated, 'advance', note='复核异常位置', fire_action='recheck',
                      evidence_token=token, **_origin(updated))
    assert client.post(path, json=review).status_code == 409
    assert _ok(client.get(path))['version'] == updated['version']
    _ok(client.post(path, json=dict(review, request_id=str(uuid4()), evidence_token=current['token'])))
    engine().dispose()
    reopened = _ok(client.get(path))
    assert reopened['coordination']['stage'] == 'field'
    assert reopened['history'][-1]['fire_action'] == 'recheck'
