"""An isolated flight service supplies two pictures. No dispatch to a real aircraft."""
import base64
import hashlib
import io
import json
import os
from datetime import timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.models import now
from tests.test_industry_aircraft_gateway import site  # noqa: F401
from tests.test_industry_flight_routes import _fire_app, action, feed, network, place
from tests.test_industry_tasks import _command, _post
from tests.test_setup_trial import _ok

PUBLIC = ['667203321df943f47e4d93029507a684792ff11dfe2ad08faa0e7a00291fbd32',
          '4faef9a1fa51e74c633277bd7774718d6b5e22e7a3d8d9678fbb0c1d81214066']


def pictures():
    if root := os.getenv('GA_FIRE_SIZE_CHECK'):
        pair = [(Path(root) / 'FLAME2' / channel / '13701.jpg').read_bytes() for channel in ('RGB', 'Thermal')]
        assert [hashlib.sha256(b).hexdigest() for b in pair] == PUBLIC
        return pair
    pair = []
    for color in ('green', 'orange'):
        buffer = io.BytesIO()
        Image.new('RGB', (254, 254), color).save(buffer, 'JPEG')
        pair.append(buffer.getvalue())
    return pair


def check_photos(client, path, pair, url, account, tmp_path, monkeypatch):
    workspace = _ok(client.get('/api/me'))['workspace_id']
    digests = []
    for raw, channel in zip(pair, ('visible', 'thermal')):
        response = client.get(url+channel)
        assert response.status_code == 200 and 'no-store' in response.headers['cache-control']
        assert response.headers['x-content-type-options'] == 'nosniff'
        with Image.open(io.BytesIO(response.content)) as served, Image.open(io.BytesIO(raw)) as source:
            assert served.format == 'PNG' and not served.info
            assert served.tobytes() == source.convert('RGB').tobytes()
        digests.append(hashlib.sha256(response.content).hexdigest())
    if os.getenv('GA_PLAYWRIGHT_PYTHON'):
        from tests.test_fire_hint_browser import _workbench
        import subprocess
        active = workspace, path.split('/tasks/')[0], None, None, None
        with _workbench(active, monkeypatch) as desk:
            data = [desk, *account[:2], str(tmp_path), digests]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], str(Path(__file__).with_name('flight_pair_browser.py'))],
                           input=json.dumps(data), text=True, check=True, timeout=75)
        engine().dispose()


def submit(client, gateway, enabled=True, *, thermal_format=None, takeoff_finding=None):
    machine, path, manage, issue, service, config = gateway
    catalogue = json.loads(config.read_text())
    catalogue['services'][0].update(corridor=network(), paired_images=enabled)
    if thermal_format:
        catalogue['services'][0].update(thermal_format=thermal_format)
    config.write_text(json.dumps(catalogue))
    _ok(client.post(manage, json=issue))
    _ok(machine.post(service + '/receive'))
    place(client, path)

    def fly(kind):
        _ok(machine.post(service + '/conditions', json=feed()))
        command = action(client, path, kind)
        _ok(client.post(path + '/aircraft', json=command))
        return _ok(machine.post(service + '/receive'))

    plan = fly('plan')
    planned = dict(request_id=plan['request_id'], task_id=plan['task_id'], device_id='DOCK-1',
                   status='planned', route_digest=plan['route_digest'], evidence_digest='1'*64,
                   plan=plan['route']['plan'])
    _ok(machine.post(service + '/receipt', json=planned))
    start = fly('start')
    flying = dict(planned, status='flying', plan=None, request_id=start['request_id'], evidence_digest='2'*64)
    if takeoff_finding:
        flying['finding'] = takeoff_finding
    _ok(machine.post(service + '/receipt', json=flying))
    return dict(flying, status='landed', grounded=True, finding='alarm')


def prepare(receipt, pair, at):
    local = at.astimezone(timezone(timedelta(hours=8)))
    times = dict(visible_at=at.isoformat(), thermal_at=at.isoformat())
    details = dict(times, visible_sha=hashlib.sha256(pair[0]).hexdigest(),
                   thermal_sha=hashlib.sha256(pair[1]).hexdigest())
    proof = digest(['flight-images-v1', receipt['status'], receipt['task_id'], receipt['request_id'], receipt['device_id'],
                    receipt['route_digest'], receipt['finding'], details])
    images = dict(times, source='onboard', visible=base64.b64encode(pair[0]).decode(),
                  thermal=base64.b64encode(pair[1]).decode())
    images['thermal_at'] = local.isoformat()
    return dict(receipt=dict(receipt, evidence_digest=proof), images=images)


@pytest.mark.parametrize('finding', ['clear', 'unknown'])
def test_only_a_bound_takeoff_without_existing_images_can_yield_to_an_alarm(finding):
    from types import SimpleNamespace
    from generic_agents.industry_aircraft_gateway import _initial_report_can_yield
    observation = dict(phase='flying', finding=finding, revision=1, route='outbound', receipt='start')
    report = SimpleNamespace(finding='alarm', route_digest='outbound')
    assert _initial_report_can_yield(observation, report, ['start'], 1)
    old = dict(observation)
    del old['phase']
    for invalid in (old, dict(observation, phase='landed'), dict(observation, phase='observed'),
                    dict(observation, revision=0), dict(observation, receipt='old'), dict(observation, route='other'),
                    dict(observation, finding='alarm'), dict(observation, images={'id':'old'}),
                    dict(observation, prior_alarm=True)):
        assert not _initial_report_can_yield(invalid, report, ['start'], 1)


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
@pytest.mark.parametrize('finding', ['clear', 'unknown'])
def test_legacy_takeoff_requires_the_original_receipt_before_accepting_alarm(client, site, finding):  # noqa: F811
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.industry_aircraft_gateway import IndustryAircraftOrder

    machine, path, _, _, service, _ = site
    landed = submit(client, site, takeoff_finding=finding)
    report = {k: landed[k] for k in ('request_id', 'task_id', 'device_id', 'route_digest')}
    upload = prepare(dict(report, status='observed', finding='alarm'), pictures(), now())
    endpoint = service + '/flight-images'

    def legacy(evidence):
        with Session(engine()) as db, db.begin():
            order = db.scalar(select(IndustryAircraftOrder).filter_by(task_id=landed['task_id']))
            observation = dict(order.data['flight_observation'])
            observation.pop('phase', None)
            assert observation['receipt'] == order.data['receipts'][-1]
            order.data = dict(order.data, flight_observation=observation, evidence_digest=evidence)
        engine().dispose()

    # A matching route and an existing receipt ID alone cannot prove takeoff.
    legacy('3'*64)
    assert machine.post(endpoint, json=upload).status_code == 409
    assert 'flight_images' not in _ok(client.get(path))['incident_evidence']
    legacy('2'*64)
    _ok(machine.post(endpoint, json=upload))
    engine().dispose()
    current = _ok(client.get(path))['incident_evidence']
    assert 'flight_images' in current and current['fusion']['sources'].count('无人机') == 1
    assert _ok(client.get(path+'/aircraft'))['status'] == 'flying'
    _ok(machine.post(endpoint, json=upload))
    assert _ok(client.get(path))['incident_evidence']['token'] == current['token']


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
@pytest.mark.parametrize('case', ['off', 'before', 'future'])
def test_flight_cannot_attach_untrusted_photos(client, site, case):  # noqa: F811
    machine, path, _, _, service, _ = site
    receipt = submit(client, site, case != 'off')
    upload = prepare(receipt, pictures(), now()+timedelta(seconds=90 if case == 'future' else -30))
    _ok(machine.post(service+'/receipt', json=upload['receipt']))
    assert machine.post(service+'/flight-images', json=upload).status_code == (403 if case == 'off' else 409)
    assert 'flight_images' not in _ok(client.get(path))['incident_evidence']


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
@pytest.mark.parametrize('landing', [None, 'clear'])
def test_inflight_return_does_not_control_aircraft_or_erase_alarm(
        client, site, landing, account, tmp_path, monkeypatch):  # noqa: F811
    machine, path, _, _, service, _ = site
    endpoint = service+'/flight-images'
    landed = submit(client, site)
    observed = {k: landed[k] for k in ('request_id', 'task_id', 'device_id', 'route_digest', 'finding')}
    observed['status'] = 'observed'
    pair = pictures()
    at = now()
    upload = prepare(observed, pair, at)

    def evidence():
        return _ok(client.get(path))['incident_evidence']

    def state():
        return _ok(client.get(path+'/aircraft'))['status']

    before = evidence()['token']
    for wrong in (dict(request_id=str(uuid4())), dict(route_digest='a'*64), dict(device_id='OTHER')):
        assert machine.post(endpoint, json=prepare(dict(observed, **wrong), pair, at)).status_code == 409
    assert machine.post(endpoint, json=prepare(observed, pair, at+timedelta(seconds=60))).status_code == 409
    assert evidence()['token'] == before and state() == 'flying'
    _ok(machine.post(endpoint, json=upload))
    engine().dispose()
    current = evidence()
    assert state() == 'flying'
    assert current['fusion']['sources'].count('无人机') == 1
    original = path + '/flight-images/' + current['flight_images']['id'] + '/visible'
    assert client.get(original).status_code == 200
    _ok(machine.post(endpoint, json=upload))
    assert machine.post(endpoint, json=prepare(dict(observed, finding='clear'), pair, at)).status_code == 409
    assert current['token'] == evidence()['token']
    if landing is None:
        check_photos(client, path, pair, original[:-len("visible")], account, tmp_path, monkeypatch)
        assert state() == 'flying' and current['token'] == evidence()['token']
    report = prepare(dict(landed, finding=landing), pair, at)
    _ok(machine.post(service+'/receipt', json=report['receipt']))
    assert state() == 'landed'
    if landing is None:
        assert evidence()['flight_images'] == current['flight_images']
        _ok(machine.post(endpoint, json=upload))
    else:
        assert '飞行中曾报告异常' in _ok(client.get(path+'/aircraft'))['observation']
        assert client.get(original).status_code == 404
        assert 'flight_images' not in evidence()
        assert machine.post(endpoint, json=upload).status_code == 409
        _ok(machine.post(endpoint, json=report))
        revised = evidence()
        assert revised['flight_images']['id'] != current['flight_images']['id']
        assert '无人机飞行中曾报告异常，降落时回报未见异常' in revised['fusion']['reasons']
        assert '无人机' not in revised['fusion']['sources']


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
def test_same_receipt_repairs_damage_but_cannot_restore_revoked_access(client, site):  # noqa: F811
    from sqlalchemy.orm import Session
    from generic_agents.fire_aircraft_pair import FlightImages

    machine, path, manage, _, service, _ = site
    upload = prepare(submit(client, site), pictures(), now())
    endpoint = service+'/flight-images'
    _ok(machine.post(service+'/receipt', json=upload['receipt']))
    _ok(machine.post(endpoint, json=upload))
    original = _ok(client.get(path))['incident_evidence']
    identity = original['flight_images']['id']
    url = path+'/flight-images/'+identity+'/thermal'
    blob = client.get(url).content
    for failure in ('corrupt', 'missing'):
        with Session(engine()) as db, db.begin():
            record = db.get(FlightImages, identity)
            if failure == 'missing':
                db.delete(record)
            else:
                record.thermal = b'broken'
        assert client.get(url).status_code == 404
        _ok(machine.post(endpoint, json=upload))
        engine().dispose()
        assert client.get(url).content == blob
        assert _ok(client.get(path))['incident_evidence']['token'] == original['token']
    automation = manage.rsplit('/', 1)[0]+'/automation'
    for enabled in (False, True):
        revision = _ok(client.get(automation))['revision']
        _ok(client.post(automation, json=dict(revision=revision, enabled=enabled)))
        engine().dispose()
        assert client.get(url).status_code == 404
        assert machine.post(endpoint, json=upload).status_code in (403, 409)
        evidence = _ok(client.get(path))['incident_evidence']
        assert 'flight_images' not in evidence
        if enabled:
            assert '无人机' not in evidence['fusion']['sources']
            assert '无人机授权配置已变化，请重新核查' in evidence['fusion']['reasons']
        else:
            assert '无人机' not in evidence.get('fusion', {}).get('sources', [])
        assert evidence['token'] != original['token']


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
def test_flight_images_cannot_follow_a_moved_point(client, site):  # noqa: F811
    machine, path, _, _, service, _ = site
    upload = prepare(submit(client, site), pictures(), now())
    _ok(machine.post(service+'/receipt', json=upload['receipt']))
    _ok(machine.post(service+'/flight-images', json=upload))
    evidence = _ok(client.get(path))['incident_evidence']
    url = '/flight-images/'+evidence['flight_images']['id']+'/visible'
    assert client.get(path+url).status_code == 200
    assert client.get(path.rsplit('/', 1)[0]+'/'+str(uuid4())+url).status_code == 404
    place(client, path, revision=1, lat=24.7)
    engine().dispose()
    moved = _ok(client.get(path))['incident_evidence']
    assert 'flight_images' not in moved and '无人机' not in moved['fusion']['sources']
    assert client.get(path+url).status_code == 404
    assert machine.post(service+'/flight-images', json=upload).status_code == 409


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
def test_flight_images_match_the_current_evidence(client, site, account, tmp_path, monkeypatch):  # noqa: F811
    machine, path, manage, issue, service, _ = site
    receipt = submit(client, site)
    pair = pictures()
    at = now()
    upload = prepare(receipt, pair, at)
    landed, images = upload['receipt'], upload['images']
    endpoint = service + '/flight-images'

    def evidence():
        return _ok(client.get(path))['incident_evidence']

    def post(body, expected):
        response = machine.post(endpoint, json=body)
        assert response.status_code == expected, (response.status_code, response.text[:120])
        assert images['visible'][:100] not in response.text

    assert client.post(endpoint, json=upload).status_code == 401
    post(upload, 409)
    from generic_agents.industry_worker import process_app
    workspace = _ok(client.get('/api/me'))['workspace_id']

    def move(note, **extra):
        row = _ok(client.get(path))
        if row['status'] == 'pending':
            row = _post(client, path, row, 'accept')
        if origin := (row.get('object_record') or {}).get('origin_token'):
            extra['origin_token'] = origin
        _post(client, path, row, 'advance', note=note, **extra)

    def process():
        assert process_app(workspace, manage.split('/')[-2])

    move('人员同步核查', continue_field=True)
    process()
    move('现场未见烟雾', findings={'field': 'clear'})
    process()
    process()
    _post(client, path, _ok(client.get(path)), 'accept')
    _ok(machine.post(service+'/receipt', json=landed))
    _ok(machine.post(service+'/receipt', json=dict(landed, status='ended', finding=None, evidence_digest='4'*64)))
    _ok(client.post(path+'/aircraft/reconcile', json={}))
    before = evidence()
    assert 'flight_images' not in before
    stale = _command(_ok(client.get(path)), 'advance', note='复核现场', fire_action='recheck',
                     **{'evidence_token': before['token']})
    for change in (dict(source='replay'), dict(visible='bad'), dict(thermal=images['visible']),
                   dict(visible_at=at.replace(tzinfo=None).isoformat()),
                   dict(thermal_at=(at+timedelta(seconds=2)).isoformat()), dict(raw='bad'),
                   dict(visible=base64.b64encode(b'not an image').decode())):
        post(dict(upload, images=dict(images, **change)), 422)
    post(dict(upload, images=dict(images, visible=images['thermal'], thermal=images['visible'])), 409)
    post(dict(upload, receipt=dict(landed, finding='clear')), 409)
    post(dict(upload, images=dict(images, thermal='X' * 2_830_000)), 413)
    assert evidence()['token'] == before['token']
    post(upload, 200)
    engine().dispose()
    current = evidence()
    assert current['token'] != before['token']
    assert current['fusion']['sources'].count('无人机') == 1
    assert current['fusion'] == before['fusion']
    assert current['conflict'] and 'exclude' not in current['fire']['choices']
    assert client.post(path, json=stale).status_code == 409
    meta = current['flight_images']
    assert meta == dict(id=meta['id'], visible_at=at.isoformat(), thermal_at=at.isoformat())
    post(upload, 200)
    assert evidence()['token'] == current['token']
    url = path+'/flight-images/'+meta['id']+'/'
    assert client.get(path+'/flight-images/'+str(uuid4())+'/visible').status_code == 404
    assert client.get(url+'other').status_code == 404
    assert machine.get(url+'visible').status_code in (401, 403)
    check_photos(client, path, pair, url, account, tmp_path, monkeypatch)
    assert evidence()['flight_images'] == meta
    revoke = dict(request_id=str(uuid4()), revision=1, enabled=False, release_id=issue['release_id'])
    _ok(client.post(manage, json=revoke))
    engine().dispose()
    post(upload, 403)
    assert client.get(url+'visible').status_code == client.get(url+'thermal').status_code == 404
    revoked = evidence()
    assert 'flight_images' not in revoked and '无人机' not in revoked['fusion']['sources']
    assert revoked['token'] != current['token']
