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


def _note(version, index, note):
    return dict(request_id=str(uuid4()), version=version, index=index, note=note)


def _no_notes(actor, endpoint, body):
    assert actor.get(endpoint).status_code in (403, 404)
    assert actor.post(endpoint, json=body).status_code in (403, 404)


def test_duty_impressions_are_versioned_independently_of_the_alarm_and_training(client, station, monkeypatch):
    wid, url, current, _, _ = station
    route, signal, _ = _incident(client, station, monkeypatch)
    endpoint = route+'/frames/'+signal+'/before-notes'
    staff = current.staff
    duty = _ok(staff.get(route))
    frames = _origin(duty)['before_alarm']['frames']
    initial = dict(version=0, frames=[dict(f, note=None, by=None) for f in frames])
    assert _ok(staff.get(endpoint)) == initial
    first = _note(0, 1, 'cloud')
    for change in (dict(index=-1), dict(index=len(frames)), dict(index=True), dict(index='1'),
                   dict(version=False), dict(version=-1), dict(note='clear'), dict(by='me'),
                   dict(request_id='bad')):
        assert staff.post(endpoint, json=dict(first, **change)).status_code == 422
    for key in first:
        assert staff.post(endpoint, json={k:v for k,v in first.items() if k!=key}).status_code == 422
    reply = staff.post(endpoint, json=first)
    saved = _ok(reply)
    assert 'no-store' in reply.headers['cache-control']
    assert saved['version'] == 1 and saved['frames'][1] == dict(frames[1], note='cloud', by='me')
    engine().dispose()
    restored = staff.get(endpoint)
    assert 'no-store' in restored.headers['cache-control'] and _ok(restored) == saved
    assert _ok(staff.post(endpoint, json=first)) == saved
    assert staff.post(endpoint, json=dict(first, note='landmark')).status_code == 409
    assert staff.post(endpoint, json=_note(0, 1, 'smoke')).status_code == 409
    assert client.post(endpoint, json=first).status_code == 409
    assert _ok(client.get(endpoint))['frames'][1] == dict(frames[1], note='cloud', by='other')
    with TestClient(app) as other:
        _, _, foreign = _operator(other, wid)
        _no_notes(other, endpoint, _note(1, 0, 'cloud'))
        other.headers['X-Workspace-ID'] = foreign
        _no_notes(other, endpoint, first)
    _no_notes(staff, endpoint.replace(signal, str(uuid4())), first)
    corrected = _ok(client.post(endpoint, json=_note(1, 1, 'landmark')))
    assert corrected['version'] == 2 and corrected['frames'][1]['by'] == 'me'
    # A late retry cannot undo the administrator's correction.
    latest = _ok(staff.post(endpoint, json=first))
    assert latest['version'] == 2 and latest['frames'][1] == dict(frames[1], note='landmark', by='other')
    after = _ok(staff.get(route))
    assert after['status'] == 'pending' and after['version'] == duty['version']
    assert after['incident_evidence']['token'] == duty['incident_evidence']['token']
    _post(staff, route, duty, 'accept')
    assert _ok(staff.get(endpoint)) == latest
    _ok(staff.post(endpoint, json=_note(2, 0, 'uncertain')))
    smoke = _note(3, 0, 'smoke')
    _ok(staff.post(endpoint, json=smoke))
    undo = _note(4, 1, None)
    result = _ok(client.post(endpoint, json=undo))
    expected = dict(version=5, frames=[dict(f) for f in initial['frames']])
    expected['frames'][0].update(note='smoke', by='other')
    assert result == _ok(client.post(endpoint, json=undo)) == expected
    with Session(engine()) as db:
        assert db.scalar(select(FireFrame).filter_by(signal=signal)).label is None
    _, _, root = _book(client, url, current, duty['id'])
    _no_notes(staff, endpoint, smoke)
    _no_notes(client, endpoint, undo)
    assert all(f['label'] is None for f in _ok(client.get(root))['frames'])


def test_two_places_in_one_before_frame_survive_takeover_without_relabelling_the_frame(
        client, station, monkeypatch):
    from tests.test_fire_alarm_areas import reading, MARKS
    from generic_agents import fire_alarm_areas

    wid, url, current, _, _ = station
    _enable(client, station)
    _replay(monkeypatch)
    original = video.worker.infer

    def detect(batch, *args):
        rows = original(batch, *args)
        rows[-1] = reading(view_stable=True)
        return rows

    monkeypatch.setattr(video.worker, 'infer', detect)
    assert video.worker.watch_once(wid)
    video.process(wid)
    route = url + '/tasks/' + _first(client, url)['task_id']
    signal = current()['frame']['signal']
    duty = _ok(client.get(route))
    assert _origin(duty)['smoke_regions'] == MARKS
    endpoint = route + '/frames/' + signal + '/before-notes'
    start = _ok(client.get(endpoint))
    assert [p['region'] for p in start['places']] == MARKS
    a, b = (p['key'] for p in start['places'])
    assert a != b
    first = dict(_note(0, 0, 'landmark'), place=a)
    assert client.post(endpoint, json=dict(first, place='1')).status_code == 422
    assert client.post(endpoint, json=dict(first, place='0'*64)).status_code == 409
    assert _ok(client.post(endpoint, json=first))['version'] == 1
    assert client.post(endpoint, json=dict(first, place=b)).status_code == 409
    staff = current.staff
    assert staff.post(endpoint, json=dict(_note(0, 0, 'smoke'), place=b)).status_code == 409
    second = dict(_note(1, 0, 'smoke'), place=b)
    result = _ok(staff.post(endpoint, json=second))
    assert result['frames'][0]['marks'] == [
        dict(note='landmark', by='other'), dict(note='smoke', by='me')]
    assert result['frames'][0]['note'] is None
    assert all(mark['note'] is None for mark in result['frames'][1]['marks'])
    engine().dispose()
    assert _ok(staff.get(endpoint)) == _ok(staff.post(endpoint, json=second)) == result
    assert _ok(client.post(endpoint, json=first))['version'] == 2
    body = _note(2, 0, 'uncertain')
    assert _ok(staff.post(endpoint, json=body))['frames'][0]['marks'] == result['frames'][0]['marks']
    undo = dict(_note(3, 0, None), place=a)
    restored = _ok(staff.post(endpoint, json=undo))
    frame = restored['frames'][0]
    assert frame['note'] == 'uncertain' and frame['marks'] == [
        dict(note=None, by=None), dict(note='smoke', by='me')]
    assert _ok(client.get(route))['incident_evidence']['token'] == duty['incident_evidence']['token']
    with Session(engine()) as db:
        assert db.scalar(select(FireFrame).filter_by(signal=signal)).label is None
    # No silent relocation, even on a retry, if the authenticated set of boxes changes.
    with monkeypatch.context() as patch:
        patch.setattr(fire_alarm_areas, 'display', lambda *_: dict(smoke_regions=MARKS[::-1]))
        assert staff.get(endpoint).status_code == 409
        assert staff.post(endpoint, json=undo).status_code == 409
    assert _ok(staff.get(endpoint)) == restored


def test_two_people_cannot_silently_overwrite_the_same_initial_view(client, station, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    route, signal, _ = _incident(client, station, monkeypatch)
    url = route+'/frames/'+signal+'/before-notes'
    staff = station[2].staff
    waiting = Barrier(2)
    def save(actor, note):
        waiting.wait(6)
        return actor.post(url,json=_note(0, 1, note))
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(save,actor,note) for actor,note in ((client,'landmark'),(staff,'cloud'))]
        replies = [job.result(timeout=12) for job in pending]
    assert sorted(r.status_code for r in replies)==[200,409]
    winner = next(r.json() for r in replies if r.status_code==200)
    for actor in (client,staff):
        saved = _ok(actor.get(url))
        assert saved['version']==1 and saved['frames'][1]['note']==winner['frames'][1]['note']


def test_stop_before_final_authorization_wins_over_a_note(client, station, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from generic_agents import fire_camera_pairs
    from generic_agents.models import Audit
    from generic_agents.fire_before_alarm import _NOTE

    wid, _, current, change, _ = station
    route, signal, _ = _incident(client, station, monkeypatch)
    url = route+'/frames/'+signal+'/before-notes'
    ready, resume = threading.Event(), threading.Event()
    lock = fire_camera_pairs._lock_source
    def delay(*args):
        ready.set()
        assert resume.wait(12)
        return lock(*args)
    monkeypatch.setattr(fire_camera_pairs, '_lock_source', delay)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(current.staff.post,url,json=_note(0,1,'cloud'))
        try:
            assert ready.wait(6)
            _ok(change('stop'))
        finally:
            resume.set()
        assert request.result(timeout=8).status_code == 404
    with Session(engine()) as db:
        assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid,action=_NOTE))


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
    for actor in (client, station[2].staff):
        _no_notes(actor, route+'/frames/'+signal+'/before-notes', _note(0, 0, 'smoke'))


def test_duty_sequence_rechecks_integrity_expiry_and_activation(client, station, monkeypatch):
    route, signal, path = _incident(client, station, monkeypatch)
    notes = route+'/frames/'+signal+'/before-notes'
    first = _note(0, 0, 'uncertain')
    saved = _ok(client.post(notes, json=first))
    assert client.get(path+'0').content == _media(0)
    q = select(FireWindow).filter_by(signal=signal)
    with Session(engine()) as db, db.begin():
        window = db.scalar(q)
        raw = window.images
        window.images = raw[:-1] + bytes([raw[-1] ^ 1])
    # Damage to any image invalidates the entire comparison, even a request for index 0.
    assert client.get(path+'0').status_code == 404
    _no_notes(client, notes, first)
    with Session(engine()) as db, db.begin():
        db.scalar(q).images = raw
        identity = db.scalar(select(FireFrame).filter_by(signal=signal)).data['photo']
        photo = db.get(Evidence, identity)
        sha = photo.sha256
        photo.sha256 = '0'*64
    _hidden(client, route, path)
    _no_notes(client, notes, _note(1, 0, 'cloud'))
    with Session(engine()) as db, db.begin():
        db.get(Evidence, identity).sha256 = sha
        window = db.scalar(q)
        expiry = window.expires_at
        window.expires_at = now() - timedelta(seconds=1)
    _hidden(client, route, path)
    _no_notes(client, notes, first)
    _no_notes(station[2].staff, notes, _note(1, 0, None))
    with Session(engine()) as db, db.begin():
        db.scalar(q).expires_at = expiry
    assert client.get(path+'0').content == _media(0)
    assert _ok(client.get(notes)) == saved
    _enable(client, station)
    # Even if a backup restores the old bytes, a new activation must not reopen them.
    with Session(engine()) as db, db.begin():
        window = db.scalar(q)
        if window:
            window.images, window.expires_at = raw, expiry
    _hidden(client, route, path)
    _no_notes(client, notes, first)
