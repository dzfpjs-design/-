"""Controlled camera originals through the live task API in an isolated workspace."""
from datetime import datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.fire_onset import FireWindow
from generic_agents.fire_review import FireFrame
from generic_agents.models import Evidence, now
from tests.test_fire_alarm_window import _book, _replay, _start
from tests.test_fire_alert_display import _first
from tests.test_fire_review import _endpoint, _media
from tests.test_industry_tasks import _operator, _post
from tests import test_industry_video as video
from tests.test_setup_trial import _ok


station = video.station  # Register the isolated camera fixture in this test module.


def _enable(client, station):
    _, url, current, change, _ = station
    _ok(change('stop'))
    row = current()
    channel = row['channels'][0]
    body = {k:row[k] for k in ('grant_id', 'version', 'grant_version')}
    body.update(action='start', channel_id=channel['id'], continuous=True, retain_before=True,
                duty_before=True, monitoring_consent=channel['history_consent'])
    endpoint = url + '/video-watch'
    assert client.put(endpoint, json=body).status_code == 409
    body.update(monitoring_consent=channel['duty_consent'])
    assert client.put(endpoint, json=dict(body, retain_before=False)).status_code in (409, 422)
    _ok(client.put(endpoint, json=body))
    assert current()['duty_before'] is True


def _incident(client, station, monkeypatch, *, legacy=False):
    wid, url, current, _, _ = station
    if legacy:
        _start(client, station)
    else:
        _enable(client, station)
    _replay(monkeypatch)
    assert video.worker.watch_once(wid)
    video.process(wid)
    route = url + '/tasks/' + _first(client, url)['task_id']
    signal = current()['frame']['signal']
    return route, signal, route + '/frames/' + signal + '/before/'


def _origin(detail):
    item, = [i for i in detail['incident_evidence']['items'] if i.get('origin')]
    return item


def _hidden(client, route, path):
    assert not any('before_alarm' in i for i in _ok(client.get(route))['incident_evidence']['items'])
    assert client.get(path+'0').status_code == 404


def test_duty_view_is_read_only_and_ends_at_archive(client, station, monkeypatch):
    wid, url, current, _, _ = station
    route, signal, path = _incident(client, station, monkeypatch)
    engine().dispose()
    detail = _ok(client.get(route))
    info = _origin(detail)['before_alarm']
    assert set(info) == {'alarm_at', 'frames'}
    assert [i['index'] for i in info['frames']] == list(range(4))
    assert all(set(i) == {'index', 'at'} for i in info['frames'])
    times = [datetime.fromisoformat(i['at']) for i in info['frames']] + [datetime.fromisoformat(info['alarm_at'])]
    assert times == sorted(set(times))
    staff = current.staff
    duty = _ok(staff.get(route))
    assert duty['can_handle'] and _origin(duty)['before_alarm'] == info
    assert client.get(route+'/frames/'+signal).content == _media(4)
    for i in range(4):
        raw = staff.get(path+str(i))
        assert raw.status_code == 200 and raw.content == _media(i)
        assert raw.headers['content-type'] == 'image/jpeg' and 'no-store' in raw.headers['cache-control']
    for index in (-1, 4, 8):
        assert client.get(path+str(index)).status_code == 404
    assert staff.get(path.replace(signal, str(uuid4()))+'0').status_code == 404
    assert staff.post(path+'0', json={}).status_code == 405
    assert staff.get(_endpoint(url, current)).status_code == 403
    with TestClient(app) as other:
        _operator(other, wid)
        reply = other.get(route)
        assert reply.status_code in (403, 404) or 'before_alarm' not in reply.text
        assert other.get(path+'0').status_code in (403, 404)
    after = _ok(client.get(route))
    assert after['version'] == detail['version'] and after['status'] == 'pending'
    assert after['incident_evidence']['token'] == detail['incident_evidence']['token']
    with Session(engine()) as db:
        frame = db.scalar(select(FireFrame).filter_by(signal=signal))
        assert frame.label is None
        assert client.get(_endpoint(url, current)+'/'+frame.id+'/onset').status_code == 404
    _post(staff, route, duty, 'accept')
    assert staff.get(path+'1').content == _media(1)
    _, _, root = _book(client, url, current, detail['id'])
    _hidden(client, route, path)
    assert staff.get(path+'0').status_code in (403, 404)
    assert client.get(root+'/0').content == _media(0)


def test_old_storage_consent_does_not_grant_duty_access(client, station, monkeypatch):
    route, signal, path = _incident(client, station, monkeypatch, legacy=True)
    assert client.get(route+'/frames/'+signal).content == _media(4)
    _hidden(client, route, path)
    _hidden(station[2].staff, route, path)


def test_duty_sequence_rechecks_integrity_expiry_and_activation(client, station, monkeypatch):
    route, signal, path = _incident(client, station, monkeypatch)
    assert client.get(path+'0').content == _media(0)
    q = select(FireWindow).filter_by(signal=signal)
    with Session(engine()) as db, db.begin():
        window = db.scalar(q)
        raw = window.images
        window.images = raw[:-1] + bytes([raw[-1] ^ 1])
    # Damage to any image invalidates the entire comparison, even a request for index 0.
    assert client.get(path+'0').status_code == 404
    with Session(engine()) as db, db.begin():
        db.scalar(q).images = raw
        identity = db.scalar(select(FireFrame).filter_by(signal=signal)).data['photo']
        photo = db.get(Evidence, identity)
        sha = photo.sha256
        photo.sha256 = '0'*64
    _hidden(client, route, path)
    with Session(engine()) as db, db.begin():
        db.get(Evidence, identity).sha256 = sha
        window = db.scalar(q)
        expiry = window.expires_at
        window.expires_at = now() - timedelta(seconds=1)
    _hidden(client, route, path)
    with Session(engine()) as db, db.begin():
        db.scalar(q).expires_at = expiry
    assert client.get(path+'0').content == _media(0)
    _enable(client, station)
    # Even if a backup restores the old bytes, a new activation must not reopen them.
    with Session(engine()) as db, db.begin():
        window = db.scalar(q)
        if window:
            window.images, window.expires_at = raw, expiry
    _hidden(client, route, path)
