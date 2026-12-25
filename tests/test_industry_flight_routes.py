"""A bearer-authenticated local gateway, no external devices, sockets or commands."""
import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from generic_agents.db import engine
from generic_agents.industry_air_route import Conditions, Corridor, evaluate
from generic_agents.models import now
from tests.test_industry_aircraft_gateway import site
from tests.test_industry_camera_views import NORTH, place
from tests.test_industry_tasks import _command
from tests.test_setup_trial import _ok


def network():
    return dict(approval='north-03', valid_until=(now()+timedelta(hours=2)).isoformat(), home='北岗',
        stops=[dict(name='北岗', longitude=115.305, latitude=26.199),
               dict(name='山口', longitude=115.310, latitude=26.2),
               dict(name='二号坡', longitude=NORTH['lon'], latitude=NORTH['lat'], coverage_m=80)],
        legs=[dict(code='detour', origin='北岗', destination='二号坡', seconds=150, distance_m=1400),
              dict(code='up', origin='北岗', destination='山口', seconds=50, distance_m=600),
              dict(code='east', origin='山口', destination='二号坡', seconds=60, distance_m=520),
              dict(code='back', origin='二号坡', destination='北岗', seconds=90, distance_m=1160)])


def feed(**changes):
    return dict(dict(device_id='DOCK-1', authorization_revision=1, approval='north-03',
        measured_at=now().isoformat(), state='ready', battery_pct=82, remaining_seconds=500,
        reserve_seconds=100, observation_seconds=60, weather_clear=True, airspace_clear=True,
        blocked_legs=[]), **changes)


def test_choose_directed_round_trip_and_protect_coverage_and_allowances():
    profile = Corridor(**network())
    result = evaluate(profile, Conditions(**feed()), NORTH, now())
    assert result['manifest']['outbound'] == ['up', 'east']
    assert result['manifest']['inbound'] == ['back']
    assert result['view']['margin_seconds'] == 140
    assert result['view']['duration_seconds'] == 260
    assert result['view']['distance_m'] == 2280
    alternate = evaluate(profile, Conditions(**feed(blocked_legs=['up'])), NORTH, now())
    assert alternate['manifest']['outbound'] == ['detour']
    assert '覆盖' in evaluate(profile, Conditions(**feed()), dict(lon=115.1, lat=26), now())['reason']
    assert '剩余时间' in evaluate(profile, Conditions(**feed()), NORTH,
                                profile.valid_until-timedelta(seconds=240))['reason']
    assert '失效' in evaluate(profile, Conditions(**feed()), NORTH, profile.valid_until)['reason']
    wrong = network()
    wrong['legs'][0]['code'] = 'back'
    with pytest.raises(ValidationError):
        Corridor(**wrong)


@pytest.mark.parametrize('change, message', [
    (dict(blocked_legs=['back']), '往返航线'), (dict(remaining_seconds=359), '还差 1 秒'),
    (dict(weather_clear=False), '气象'), (dict(airspace_clear=False), '空域'),
    (dict(state='low_battery'), '电量不足'), (dict(state='grounded'), '不能起飞'),
    (dict(state='link_lost'), '失联'), (dict(battery_pct=0), '电量不足')])
def test_do_not_infer_command_permission(change, message):
    result = evaluate(Corridor(**network()), Conditions(**feed(**change)), NORTH, now())
    assert message in result['reason'] and 'manifest' not in result


@pytest.fixture
def routes(client, site, request):
    machine, path, manage, issue, service, config = site
    catalogue = json.loads(config.read_text())
    catalogue['services'][0]['corridor'] = network()
    if getattr(request, 'param', False):
        catalogue['services'][0]['paired_images'] = True
    config.write_text(json.dumps(catalogue))
    _ok(client.post(manage, json=issue))
    assert _ok(machine.post(service+'/receive'))['authorization_revision'] == 1
    assert not _ok(client.get(path+'/aircraft'))['actions']
    return machine, path, manage, service


def action(client, path, kind):
    status = _ok(client.get(path+'/aircraft'))
    assert kind in status['actions']
    return _command(_ok(client.get(path)), kind, route_token=status.get('route_token'))


def test_controller_identity_stale_telemetry_position_and_replay(client, routes, monkeypatch):
    machine, path, manage, service = routes
    target, status = service+'/conditions', path+'/aircraft'
    assert client.post(target, json=feed()).status_code == 401
    assert machine.post(target, json=feed(device_id='DOCK-2')).status_code == 403
    assert machine.post(target, json=feed(authorization_revision=2)).status_code == 403
    assert machine.post(target, json=feed(blocked_legs=['no-such-leg'])).status_code == 409
    assert machine.post(target, json=feed(measured_at=(now()-timedelta(seconds=47)).isoformat())).status_code == 409
    first = feed()
    _ok(machine.post(target, json=first))
    _ok(machine.post(target, json=first))
    assert '位置' in _ok(client.get(status))['message']
    place(client, path)
    assert _ok(client.get(manage))['route']['legs'] == 4
    plan = action(client, path, 'plan')
    assert client.post(status, json=dict(plan, route_token=None)).status_code == 409
    _ok(machine.post(target, json=feed(battery_pct=79)))
    assert machine.post(target, json=first).status_code == 409
    assert client.post(status, json=plan).status_code == 409
    with monkeypatch.context() as clock:
        clock.setattr('generic_agents.industry_aircraft_gateway.now', lambda: now()+timedelta(minutes=1))
        _ok(machine.post(service+'/receive'))
        assert not _ok(client.get(status))['actions']


def test_low_battery_latches_pending_command_and_requires_grounded_receipt(client, routes):
    machine, path, _, service = routes
    place(client, path)
    _ok(machine.post(service+'/conditions', json=feed()))
    plan = action(client, path, 'plan')
    queued = _ok(client.post(path+'/aircraft', json=plan))
    assert queued['status'] == 'queued'
    _ok(machine.post(service+'/conditions', json=feed(state='low_battery')))
    _ok(machine.post(service+'/conditions', json=feed()))
    response = _ok(machine.post(service+'/receive'))
    assert response['kind'] == 'reconcile' and 'action' not in response
    assert _ok(client.get(path+'/aircraft'))['status'] == 'cancelled'
    ended = dict(status='ended', request_id=plan['request_id'], task_id=response['task_id'],
                 route_digest=response['route_digest'], device_id='DOCK-1', evidence_digest='9'*64)
    assert machine.post(service+'/receipt', json=ended).status_code == 409
    _ok(machine.post(service+'/receipt', json=dict(ended, grounded=True)))
    assert _ok(client.get(path+'/aircraft'))['status'] == 'ended'


def test_flight_plan_start_lost_link_recovery_and_low_battery_return(client, routes):
    machine, path, _, service = routes
    place(client, path)
    target, status = service+'/conditions', path+'/aircraft'
    receive, receipt = service+'/receive', service+'/receipt'
    _ok(machine.post(target, json=feed()))
    plan = action(client, path, 'plan')
    _ok(client.post(status, json=plan))
    record = _ok(machine.post(receive))
    assert record['route']['outbound'] == ['up','east']
    result = dict(request_id=plan['request_id'], task_id=record['task_id'], device_id='DOCK-1',
        status='planned', route_digest=record['route_digest'], evidence_digest='1'*64,
        plan=record['route']['plan'])
    assert machine.post(receipt, json=dict(result, route_digest='0'*64)).status_code == 409
    assert machine.post(receipt, json=dict(result, plan=dict(result['plan'], duration_seconds=89))).status_code == 409
    _ok(machine.post(receipt, json=result))
    engine().dispose()
    _ok(machine.post(target, json=feed(state='grounded')))
    blocked = _ok(client.get(status))
    assert blocked['actions'] == ['finish'] and '不能起飞' in blocked['message']
    _ok(machine.post(target, json=feed()))
    start = action(client, path, 'start')
    _ok(client.post(status, json=start))
    assert _ok(machine.post(receive))['route_digest'] == record['route_digest']
    flying = dict(result, status='flying', plan=None, request_id=start['request_id'], evidence_digest='2'*64)
    _ok(machine.post(receipt, json=flying))
    _ok(machine.post(target, json=feed(state='link_lost')))
    engine().dispose()
    lost = _ok(client.get(status))
    assert not lost['actions'] and lost['can_continue_field'] and '中断' in lost['message']
    assert 'action' not in _ok(machine.post(receive))
    _ok(machine.post(target, json=feed(state='airborne', return_authorized=True, request_id=plan['request_id'])))
    assert not _ok(client.get(status))['actions']
    _ok(machine.post(target, json=feed(state='low_battery', return_authorized=True,
                                       request_id=start['request_id'], battery_pct=24)))
    assert '电量不足' in _ok(client.get(status))['message']
    home = action(client, path, 'return')
    _ok(client.post(status, json=home))
    assert _ok(machine.post(receive))['action'] == 'return'
    assert _ok(machine.post(receive))['kind'] == 'reconcile'
    ended = dict(flying, status='ended', request_id=home['request_id'], evidence_digest='3'*64)
    assert machine.post(receipt, json=ended).status_code == 409
    _ok(machine.post(receipt, json=dict(ended, grounded=True)))
    engine().dispose()
    assert _ok(client.get(status))['status'] == 'ended'


def test_same_coverage_updated_location_blocks_pending_order(client, routes):
    machine, path, _, service = routes
    place(client, path)
    _ok(machine.post(service+'/conditions', json=feed()))
    _ok(client.post(path+'/aircraft', json=action(client, path, 'plan')))
    # Still in range, but the dispatcher did not confirm this revision.
    place(client, path, revision=1, lat=NORTH['lat'] + 0.0001)
    updated = _ok(machine.post(service+'/receive'))
    assert updated['kind'] == 'reconcile' and 'action' not in updated
    assert _ok(client.get(path+'/aircraft'))['status'] == 'cancelled'


def _fire_app(client):
    from tests.test_forest_agent_journeys import _publish
    return _publish(client, _ok(client.get('/api/me'))['user_id'])


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
@pytest.mark.parametrize('landing,routes', [('alarm', False), ('clear', False), ('unknown', False),
                                            (None, False), ('airborne', True)], indirect=['routes'],
                         ids=['alarm', 'clear', 'unknown', 'None', 'airborne'])
def test_field_clear_cannot_exclude_after_a_new_verified_flight_alarm(
        client, routes, site, landing, account, tmp_path, monkeypatch):
    from uuid import uuid4
    from generic_agents.industry_worker import process_app
    from tests.test_industry_camera_views import VIEW
    from tests.test_industry_multisource import _camera
    from tests.test_industry_observation import _ingest
    from tests.test_industry_tasks import _post

    machine, path, manage, service = routes
    place(client, path)
    workspace = _ok(client.get('/api/me'))['workspace_id']
    app_id = manage.split('/')[-2]

    def tick():
        return process_app(workspace, app_id)

    def read():
        return _ok(client.get(path))

    def sign():
        row = read()
        if row['status'] == 'pending':
            _post(client, path, row, 'accept')
        return read()

    def advance(note, **data):
        row = sign()
        if origin := (row.get('object_record') or {}).get('origin_token'):
            data['origin_token'] = origin
        if row['incident_evidence'].get('fire'):
            data['evidence_token'] = row['incident_evidence']['token']
        _post(client, path, row, 'advance', note=note, **data)

    def send(kind):
        _ok(machine.post(service+'/conditions', json=feed()))
        request = action(client, path, kind)
        _ok(client.post(path+'/aircraft', json=request))
        record = _ok(machine.post(service+'/receive'))
        assert record['request_id'] == request['request_id'] and record['action'] == kind
        return record

    receipt = service+'/receipt'
    plan = send('plan')
    result = dict(request_id=plan['request_id'], task_id=plan['task_id'], device_id='DOCK-1',
                  status='planned', route_digest=plan['route_digest'], evidence_digest='1'*64,
                  plan=plan['route']['plan'])
    assert machine.post(receipt, json=dict(result, finding='alarm')).status_code == 409
    _ok(machine.post(receipt, json=result))
    start = send('start')
    flying = dict(result, status='flying', plan=None, request_id=start['request_id'], evidence_digest='2'*64)
    airborne = landing == 'airborne'
    if airborne:
        landing = 'clear'
    early = landing != 'alarm'
    if early:
        flying['finding'] = 'clear' if airborne else 'alarm'
    _ok(machine.post(receipt, json=flying))
    if airborne:
        from tests.test_fire_flight_images import pictures, prepare
        initial = read()['incident_evidence']
        assert '无人机' not in initial['fusion']['sources']
        assert '仍需现场核实' in _ok(client.get(path+'/aircraft'))['observation']
        report = {k: flying[k] for k in ('task_id', 'request_id', 'route_digest', 'device_id')}
        report.update(status='observed', finding='alarm')
        pair, at = pictures(), now()
        endpoint = service+'/flight-images'
        for bad, stamp in ((dict(report, finding='clear'), at), (dict(report, route_digest='0'*64), at),
                           (dict(report, request_id=str(uuid4())), at), (report, at-timedelta(minutes=3))):
            assert machine.post(endpoint, json=prepare(bad, pair, stamp)).status_code == 409
        assert read()['incident_evidence']['token'] == initial['token']
        upload = prepare(report, pair, at)
        _ok(machine.post(endpoint, json=upload))
        alert_token = read()['incident_evidence']['token']
        assert alert_token != initial['token']
        _ok(machine.post(receipt, json=flying))
        _ok(machine.post(endpoint, json=upload))
        assert read()['incident_evidence']['token'] == alert_token
        assert _ok(client.get(path+'/aircraft'))['status'] == 'flying'
    if early:
        engine().dispose()
        observed = read()['incident_evidence']
        assert ('flight_images' in observed) == airborne and '无人机' in observed['fusion']['sources']

    # Withdraw the detector grant. The new flight report must be sufficient
    # by itself to challenge the signed clear camera and ground observations.
    grants = manage.rsplit('/', 1)[0] + '/observation-grants'
    grant, = _ok(client.get(grants))['grants']
    binding = {k: v for k, v in grant.items() if k not in ('available', 'subject')}
    _ok(client.put(grants, json=dict(binding, bound=False)))
    camera = dict(_camera(client, binding), version=0, camera_view=VIEW,
                  metric='smoke_detected', threshold=None)
    _ok(client.put(grants, json=camera))
    _ingest(client, camera, dict(smoke_detected=False))

    # Dispatch and field feedback proceed while the flight is still open.
    advance('现场人员同步核实', continue_field=True)
    assert tick()
    assert sign()['coordination']['stage'] == 'field'
    advance('现场未见烟雾', findings={'field': 'clear'})
    if early:
        # Finish the flight before assessment, so a changed assessment token
        # cannot independently protect the decision from losing this alarm.
        before = read()['incident_evidence']
    else:
        assert tick() and tick()
        before = sign()['incident_evidence']
        assert 'exclude' in before['fire']['choices']
        assert not before['fusion']['sources'] and not before['conflict']

    landed = dict(flying, status='landed', grounded=True, finding=landing, evidence_digest='3'*64)
    assert client.post(receipt, json=landed).status_code == 401
    assert machine.post(receipt, json=dict(landed, route_digest='0'*64)).status_code == 409
    assert read()['incident_evidence']['token'] == before['token']
    _ok(machine.post(receipt, json=landed))
    _ok(machine.post(receipt, json=landed))
    if airborne:
        assert machine.post(endpoint, json=upload).status_code == 409
        assert client.get(path+'/flight-images/'+observed['flight_images']['id']+'/thermal').status_code == 404
    _ok(machine.post(receipt, json=dict(landed, status='ended', finding=None, evidence_digest='4'*64)))
    _ok(client.post(path+'/aircraft/reconcile', json={}))
    if early:
        _ok(machine.post(receipt, json=flying))
        assert tick() and tick()
        sign()
    engine().dispose()
    row = read()
    current = row['incident_evidence']
    disputed = landing in ('clear', 'unknown')
    assert current['fusion']['sources'].count('无人机') == int(not disputed)
    assert any('飞行中曾报告异常' in r for r in current['fusion']['reasons']) == disputed
    if disputed:
        label = '未见异常' if landing == 'clear' else '无法判明'
        assert '无人机飞行中曾报告异常，降落时回报'+label in current['fusion']['reasons']
        drone, = [x for x in current['fusion']['channels'] if x['name']=='无人机']
        assert drone['label']=='飞行中曾报警'
        earlier, later = drone['reports']
        assert earlier['at'] and earlier['at'] < later['at']
        assert current['fire']['title']=='请再次核查'
    assert 'flight_images' not in current
    assert current['fusion']['conflict'] and current['conflict']
    if landing is not None:
        assert current['token'] != before['token']
    assert 'exclude' not in current['fire']['choices'] and 'recheck' in current['fire']['choices']
    for token in (before['token'], current['token']):
        cmd = _command(row, 'advance', note='按原反馈排除', evidence_token=token, fire_action='exclude')
        assert client.post(path, json=cmd).status_code == 409
    assert read()['version'] == row['version']

    if landing == 'clear':
        import os
        import subprocess
        from pathlib import Path
        if runtime := os.getenv('GA_PLAYWRIGHT_PYTHON'):
            from tests.test_fire_hint_browser import _workbench
            active = workspace, path.split('/tasks/')[0], None, None, None
            with _workbench(active, monkeypatch) as desk:
                data = [desk, *account[:2], str(tmp_path), None]
                subprocess.run([runtime, str(Path(__file__).with_name('flight_pair_browser.py'))],
                               input=json.dumps(data), text=True, check=True, timeout=75)
            engine().dispose()
            assert read()['incident_evidence']['token'] == current['token']

    release = site[3]['release_id']
    revoke = dict(request_id=str(uuid4()), revision=1, enabled=False, release_id=release)
    _ok(client.post(manage, json=revoke))
    engine().dispose()
    revoked = read()['incident_evidence']
    assert revoked['token'] != current['token']
    assert '无人机' not in revoked['fusion']['sources']
    assert not any('飞行中曾报告异常' in r for r in revoked['fusion']['reasons'])
