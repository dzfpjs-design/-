"""Use the real workspace, registration, app and grant paths. Never fetch external media."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents import industry_sources as sources
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.models import Capability, Evidence, Membership, SetupMaterial, User, Workspace
from generic_agents.security import password_hash
from tests.test_industry_preview import URL, _body
from tests.test_setup_trial import _ok

PUBLIC = '/api/public-observations'


@pytest.fixture
def requests(monkeypatch):
    calls = []

    def fetch(url, kind):
        calls.append((url, kind))
        data = BytesIO()
        Image.new('RGB', (32, 32), 'green').save(data, 'JPEG')
        return Response(data.getvalue(), media_type='image/jpeg',
                        headers={'X-Source-Last-Modified': 'Thu, 01 Jan 2026 01:00:00 GMT'})

    monkeypatch.setattr(sources, 'remote_image', fetch)
    return calls


def _register(client, provider='nps_redwood', publish=True):
    source = _ok(client.post(PUBLIC + '/registrations', json={
        'provider_id': provider, 'confirm_read_only': True}))
    identity = source['source_id']
    if publish:
        published = _ok(client.post(f'{PUBLIC}/{identity}/publish', json={
            'version': source['version'], 'confirm_read_only': True}))
        assert published['status'] == 'published'
    return identity


def _create(client, body=None):
    frozen = _ok(client.post(URL, json=body or _body(client)))
    return f"{URL}/{frozen['id']}/references", frozen


def _put(client, path, version=0, bound=True):
    return client.put(path, json={'version': version, 'bound': bound})


def test_explicit_grant_and_revocation_survive_reload(client, requests):
    base, frozen = _create(client)
    camera = _register(client)
    path = f'{base}/{camera}'
    preview = path + '/preview.jpg'
    listing = _ok(client.get(base))
    assert len(listing) == 1 and not listing[0]['bound'] and listing[0]['available']
    assert client.get(preview).status_code == 404 and requests == []
    assert _put(client, path, bound=1).status_code == 422
    assert _ok(_put(client, path)) == {'bound': True, 'version': 1, 'source_id': camera}
    assert _put(client, path).status_code == 409
    engine().dispose()
    assert _ok(client.get(base))[0]['bound']
    with Session(engine()) as db:
        before = db.scalar(select(func.count()).select_from(Evidence))
    reply = client.get(preview, params={'note': '该字段不可外发'})
    assert reply.status_code == 200 and reply.headers['content-type'] == 'image/jpeg'
    assert 'possible_low_contrast' in reply.headers['x-reference-quality']
    assert reply.headers['x-source-last-modified'] and 'x-image-date-utc' not in reply.headers
    assert 'no-store' in reply.headers['cache-control']
    assert datetime.fromisoformat(reply.headers['x-reference-retrieved-at']).tzinfo
    assert requests == [('https://www.nps.gov/webcams-redw/Jed_Smith.jpg', 'snapshot')]
    assert _ok(client.get(URL + '/' + frozen['id'])) == frozen
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Evidence)) == before
        db.get(SetupMaterial, frozen['source']['id']).archived = True
        db.commit()
    assert _ok(_put(client, path, 1, False))['version'] == 2
    engine().dispose()
    assert not _ok(client.get(base))[0]['bound']
    assert client.get(preview).status_code == 404 and len(requests) == 1


def test_publication_and_version_pins(client, requests):
    base, _ = _create(client)
    draft = _register(client, publish=False)
    live = _register(client, 'usgs_kilauea')
    assert _ok(client.get(base)) == []
    assert _put(client, f'{base}/{draft}').status_code == 409
    assert _put(client, f'{base}/{live}').status_code == 422
    path = base + '/' + _register(client, 'nasa_modis')
    _ok(_put(client, path))
    with Session(engine()) as db:
        db.get(Capability, path.split('/')[-1]).version += 1
        db.commit()
    stale = _ok(client.get(base))[0]
    assert stale['bound'] and not stale['available']
    assert client.get(path + '/preview.jpg').status_code == 409 and not requests
    _ok(_put(client, path, 1, False))
    _ok(_put(client, path, 2, True))


def test_satellite_area_and_time_are_not_assumed(client, requests, monkeypatch):
    base, _ = _create(client)
    path = base + '/' + _register(client, 'nasa_modis')
    _ok(_put(client, path))
    preview = path + '/preview.jpg'
    for query in ('date=2000-02-31', 'date=2999-01-01', 'x=1', 'z=10', 'z=1&x=1&y=2', 'x=-1&y=0'):
        assert client.get(preview + '?' + query).status_code == 422
    assert not requests
    requested = (datetime.now(timezone.utc).date() - timedelta(days=2)).isoformat()
    reply = client.get(preview)
    assert reply.status_code == 200 and reply.headers['x-requested-date-utc'] == requested
    assert 'x-image-date-utc' not in reply.headers
    assert requests[0][0].endswith(f'/{requested}/GoogleMapsCompatible_Level9/9/220/423.jpg')

    def nasa(url, kind):
        assert kind == 'satellite' and url.endswith('/2023-04-06/GoogleMapsCompatible_Level9/2/1/3.jpg')
        return Response(b'frame', headers={'X-Image-Date-UTC': '2023-04-05'})

    monkeypatch.setattr(sources, 'remote_image', nasa)
    reply = client.get(preview + '?date=2023-04-06&z=2&x=3&y=1')
    assert reply.headers['x-image-date-utc'] == '2023-04-05'
    assert reply.headers['x-requested-date-utc'] == '2023-04-06'


def test_grant_changed_during_download_or_remote_failure(client, requests, monkeypatch):
    base, _ = _create(client)
    path = base + '/' + _register(client)
    _ok(_put(client, path))
    preview = path + '/preview.jpg'

    def unavailable(*args):
        raise HTTPException(502, '暂时无法读取')

    monkeypatch.setattr(sources, 'remote_image', unavailable)
    assert client.get(preview).status_code == 502

    def stale(*args):
        _ok(_put(client, path, 1, False))
        _ok(_put(client, path, 2, True))
        return Response(b'obsolete-frame')

    monkeypatch.setattr(sources, 'remote_image', stale)
    reply = client.get(preview)
    assert reply.status_code == 409 and b'obsolete-frame' not in reply.content


def test_grants_are_scoped_to_app_actor_and_workspace(client, account, requests):
    body = _body(client)
    plain = uuid4().hex
    with Session(engine()) as db:
        member = User(username='staff-' + uuid4().hex, password_hash=password_hash(plain))
        workspace = Workspace(name='独立行业工作区')
        db.add_all([member, workspace])
        db.flush()
        uid, username, other = member.id, member.username, workspace.id
        db.add_all([Membership(workspace_id=account[2], user_id=uid, role='operator'),
                    Membership(workspace_id=other, user_id=uid, role='admin')])
        db.commit()
    private, _ = _create(client, body)
    base, _ = _create(client, {**body, 'request_id': str(uuid4()),
                               'bindings': {**body['bindings'], '现场核查人员': uid}})
    camera = _register(client)
    path = base + '/' + camera
    with TestClient(app) as staff:
        login = _ok(staff.post('/api/login', json={'username': username, 'password': plain}))
        staff.headers.update({'X-CSRF-Token': login['csrf_token'], 'X-Workspace-ID': account[2]})
        assert _ok(staff.get(base)) == []
        assert _put(staff, path).status_code == 403
        _ok(_put(client, path))
        assert _ok(staff.get(base))[0]['bound']
        assert staff.get(path + '/preview.jpg').status_code == 200
        assert _put(staff, path, 1, False).status_code == 403
        assert staff.get(private).status_code == 404
        assert client.get(private + '/' + camera + '/preview.jpg').status_code == 404
        staff.headers['X-Workspace-ID'] = other
        assert staff.get(path + '/preview.jpg').status_code == 404
        foreign = _register(staff)
        assert _put(client, base + '/' + foreign).status_code == 404
        assert len(requests) == 1
