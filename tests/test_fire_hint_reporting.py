"""An on-duty reviewer can refer a recent weak frame without turning it into a machine alert."""
from datetime import timedelta
import re

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_task_models import IndustryIncident, IndustryTask
from generic_agents.models import MediaChannel, Observation, now
from tests.test_fire_fusion import _context_grant, _hotspot
from tests.test_fire_hints import _shoot
from tests.test_fire_review import _change, _endpoint, _media
from tests.test_industry_observation import _ingest
from tests.test_industry_tasks import _create
from tests import test_industry_video as video
from tests.test_setup_trial import _ok

station = video.station


@pytest.fixture
def lead(client, station, monkeypatch):
    wid, url, current, _, _ = station
    path = _endpoint(url, current)
    _shoot(wid, monkeypatch, 13)
    frame, = _ok(client.get(path + '?view=hints'))['frames']
    base = path + '/hint/' + frame['id']

    def read():
        reply = client.get(base + '/context')
        assert 'no-store' in reply.headers['cache-control']
        return _ok(reply)

    def vote(label='smoke'):
        _change(client, path, 'hint_label', frame_id=frame['id'], label=label)
        return read()['confirmation']

    return frame, base, read, vote


def test_deliberate_report_survives_reload_and_never_consumes_the_learning_example(client, station, lead):
    wid, url, current, change, _ = station
    frame, base, read, vote = lead
    info = read()
    assert info['active'] and info['confirmation'] is None and info['report'] is None
    assert current.staff.get(base + '/context').status_code == 403
    token = vote()
    assert re.fullmatch('[a-f0-9]{64}', token)
    assert not _ok(client.get(url + '/tasks'))['items']
    body = dict(confirmation=token)
    assert current.staff.post(base + '/report', json=body).status_code == 403
    assert client.post(base + '/report', json=dict(confirmation='0'*64)).status_code == 409
    result = _ok(client.post(base + '/report', json=body))
    assert not result['linked']
    engine().dispose()
    assert read()['report'] == result
    assert _ok(client.post(base + '/report', json=body)) == result
    path = url + '/tasks/' + result['task_id']
    assert _ok(client.get(path))['urgent']
    photo_url = path + '/reports/' + frame['id'] + '/photo'
    photo = client.get(photo_url)
    assert photo.status_code == 200 and photo.content == _media(13)
    assert 'no-store' in photo.headers['cache-control']
    with Session(engine()) as db:
        record = db.get(FireFrame, frame['id'])
        assert record.task_id is None and record.label == 'smoke'
        assert db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid)) is None
        task, = db.scalars(select(IndustryTask).filter_by(workspace_id=wid))
        assert task.id == result['task_id'] and task.subject == frame['subject']
        incident = db.scalar(select(IndustryIncident).filter_by(task_id=task.id))
        assert len(incident.reports) == 1
    confirmed = _ok(client.get(_endpoint(url, current) + '?view=confirmed'))
    assert [r['id'] for r in confirmed['frames']] == [frame['id']]
    assert _ok(client.get(path))['alert']['reports'][0]['hint_frame'] == frame['id']
    assert current.staff.get(photo_url).status_code == 403
    assert vote('uncertain') is None
    assert _ok(client.get(path))['alert']['reports'][0]['hint_corrected']
    assert read()['report'] == result
    assert client.get(photo_url).content == _media(13)
    _ok(change('stop'))
    engine().dispose()
    denied = client.get(photo_url)
    assert denied.status_code in (403, 404, 409) and denied.content != _media(13)


def test_expired_camera_frame_cannot_be_reported_with_an_earlier_confirmation(client, station, lead, monkeypatch):
    from generic_agents import fire_hint_reporting

    _, url, _, _, _ = station
    _, base, read, vote = lead
    token = vote()
    assert token
    # The fixture's grant expires after 300 seconds, before the 15 minute ceiling.
    later = now() + timedelta(seconds=301)
    monkeypatch.setattr(fire_hint_reporting, 'now', lambda: later)
    stale = read()
    assert not stale['active'] and stale['confirmation'] is None and stale['report'] is None
    assert client.post(base + '/report', json=dict(confirmation=token)).status_code == 409
    assert not _ok(client.get(url + '/tasks'))['items']


def test_camera_replay_does_not_survive_review_as_live_evidence(client, station, lead):
    _, url, _, _, _ = station
    frame, base, read, vote = lead
    token = vote()
    with Session(engine()) as db, db.begin():
        obs = db.get(Observation, db.get(FireFrame, frame['id']).signal)
        obs.data = dict(obs.data, replay=True)
    assert not read()['active']
    assert client.post(base + '/report', json=dict(confirmation=token)).status_code == 409
    assert not _ok(client.get(url + '/tasks'))['items']


def test_overlapping_footprint_uses_the_edge_of_the_view_and_pixel_uncertainty():
    from generic_agents.industry_camera import footprint_overlaps
    view = dict(longitude=117., latitude=24., heading=0., hfov=60., range_m=2000., obstruction='clear')
    far = dict(lon=117., lat=24.019)
    assert footprint_overlaps(view, far, 200)
    assert not footprint_overlaps(view, far, 90)
    right = dict(lon=117.009, lat=24.009)
    assert footprint_overlaps(view, right, 350)
    assert not footprint_overlaps(view, right, 80)
    assert not footprint_overlaps(view, dict(lon=117., lat=23.991), 200)
    assert not footprint_overlaps(dict(view, obstruction='blocked'), far, 500)
    assert not footprint_overlaps(None, far, 500)


def test_weak_smoke_after_signal_loss_requires_its_own_intake(client, station, monkeypatch):
    wid, url, current, _, _ = station
    warning = video.worker.infer()[0]
    monkeypatch.setattr(video.worker, 'infer', lambda *a: [dict(warning, signal_missing=True, visibility='limited')])
    assert video.worker.watch_once(wid)
    video.process(wid)
    original, = _ok(client.get(url + '/tasks'))['items']
    _shoot(wid, monkeypatch, 13)
    path = _endpoint(url, current)
    frame, = _ok(client.get(path + '?view=hints'))['frames']
    _change(client, path, 'hint_label', frame_id=frame['id'], label='smoke')
    base = path + '/hint/' + frame['id']
    token = _ok(client.get(base + '/context'))['confirmation']
    result = _ok(client.post(base + '/report', json=dict(confirmation=token)))
    assert not result['linked'] and result['task_id'] != original['id']


def test_stopping_and_restarting_watch_cannot_reactivate_an_old_label(client, station, lead):
    _, url, _, change, _ = station
    _, base, read, vote = lead
    token = vote()
    _ok(change('stop'))
    _ok(change('start'))
    assert not read()['active']
    assert client.post(base + '/report', json=dict(confirmation=token)).status_code == 409
    assert not _ok(client.get(url + '/tasks'))['items']


@pytest.mark.parametrize('outside', [False, True])
def test_manual_report_links_to_the_active_same_place_smoke_only_once(client, station, lead, outside):
    _, url, _, _, _ = station
    frame, base, read, vote = lead
    grants = _ok(client.get(url + '/observation-grants'))
    key, = [b['key'] for b in grants['businesses'] if b['smoke']]
    command = _create(key, title='疑似烟雾', subject=frame['subject'], description='巡护员上报',
                      release_id=grants['release_id'])
    original = _ok(client.post(url + '/tasks', json=command))
    if outside:
        from tests.test_industry_camera_views import place
        place(client, url + '/tasks/' + original['id'])
    payload = dict(confirmation=vote())
    result = _ok(client.post(base + '/report', json=payload))
    if outside:
        assert not result['linked'] and result['task_id'] != original['id']
        assert client.get(url + '/tasks/' + original['id'] + '/reports/' + frame['id'] + '/photo').status_code == 404
        return
    assert result['linked'] and result['task_id'] == original['id']
    engine().dispose()
    assert _ok(client.post(base + '/report', json=payload)) == read()['report'] == result
    with Session(engine()) as db:
        reports = db.scalar(select(IndustryIncident).filter_by(task_id=original['id'])).reports
        assert len(reports) == 2 and reports[0]['note'] == '巡护员上报'


def test_confirmation_expires_after_correction_or_camera_generation_change(client, station, lead):
    wid, url, _, _, _ = station
    _, base, _, vote = lead
    old = vote()
    assert vote('uncertain') is None
    assert client.post(base + '/report', json=dict(confirmation=old)).status_code == 409
    latest = vote()
    assert latest and latest != old
    assert client.post(base + '/report', json=dict(confirmation=old)).status_code == 409
    with Session(engine()) as db, db.begin():
        channel = db.scalar(select(MediaChannel).filter_by(workspace_id=wid))
        channel.data = dict(channel.data, generation=channel.data['generation'] + 1)
    assert client.get(base + '/context').status_code == 409
    assert client.post(base + '/report', json=dict(confirmation=latest)).status_code == 409
    assert not _ok(client.get(url + '/tasks'))['items']


def test_sensor_refresh_before_and_after_arrival_and_expiry(client, station, lead, monkeypatch):
    from generic_agents import fire_hint_reporting
    _, url, _, _, sensor = station
    _, _, read, vote = lead
    token = vote()
    initial = read()
    assert not initial['related'] and 'satellite_check' not in initial
    assert 0 < initial['context_refresh_in'] <= 10
    _ingest(client, sensor, dict(smoke_concentration=89), age=sensor['max_age_seconds']-6)
    stamp = now()
    monkeypatch.setattr(fire_hint_reporting, 'now', lambda: stamp)
    engine().dispose()
    active = read()
    sensor_row, = active['related']
    assert sensor_row['kind'] == 'sensor' and sensor_row['level'] == 'alert'
    assert 0 < active['context_refresh_in'] <= active['related_valid_for']['sensor'] <= 6
    assert active['confirmation'] == token
    monkeypatch.setattr(fire_hint_reporting, 'now', lambda: stamp+timedelta(seconds=7))
    cleared = read()
    assert cleared['confirmation'] == token and cleared['active'] and not cleared['related']
    assert 0 < cleared['context_refresh_in'] <= 10
    _ok(client.put(url+'/observation-grants', json=dict(sensor, version=1, bound=False)))
    revoked = read()
    assert revoked['confirmation'] == token and not revoked['related']
    assert 'context_refresh_in' not in revoked and 'related_valid_for' not in revoked
    assert not _ok(client.get(url+'/tasks'))['items']


def test_context_only_uses_fresh_authorized_observations_and_never_issues_a_task(client, station, lead):
    _, url, _, _, sensor = station
    _, _, read, _ = lead
    grants = url + '/observation-grants'
    weather = _context_grant(client, sensor, 'wind', 'sensor', 'fire_weather', 'wind_m_s')
    sat = _context_grant(client, sensor, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    version = _ok(client.put(grants, json=weather))['version']
    _ok(client.put(grants, json=sat))
    other = _ok(client.post(grants + '/monitoring-objects', json={'name':'另一处林班'}))
    remote = dict(weather, entity_id=other['id'])
    _ok(client.put(grants, json=remote))
    _ingest(client, remote, dict(wind_m_s=15, humidity_pct=20))
    _ingest(client, weather, dict(wind_m_s=8, humidity_pct=29), age=1020)
    _ingest(client, sensor, dict(smoke_concentration=89), age=420)
    assert not read()['related']
    _ingest(client, weather, dict(wind_m_s=9, humidity_pct=30, rain_mm=0))
    _ingest(client, sat, _hotspot(now() - timedelta(seconds=1)))
    assert [r['kind'] for r in read()['related']] == ['weather']  # Distant pixel, same object.
    _ingest(client, sat, dict(_hotspot(now() - timedelta(seconds=1)), latitude=24.009, longitude=117.))
    observation = _ingest(client, sensor, dict(smoke_concentration=88))
    engine().dispose()
    rows = read()['related']
    assert {r['kind'] for r in rows} == {'sensor', 'weather', 'thermal'}
    assert all(set(r) == {'kind', 'level', 'at', 'text'} and r['text'] and r['at'] for r in rows)
    assert next(r for r in rows if r['kind'] == 'sensor')['level'] == 'alert'
    _ok(client.put(grants, json=dict(weather, version=version, bound=False)))
    with Session(engine()) as db, db.begin():
        sample = db.get(Observation, observation)
        sample.data = dict(sample.data, replay=True)
    remaining = read()['related']
    assert [r['kind'] for r in remaining] == ['thermal']
    assert not _ok(client.get(url + '/tasks'))['items']


_LEFT = [.05, .10, .15, .20]
_RIGHT = [.75, .70, .85, .80]


def _refer(client, station, patch, serial, area):
    wid, url, current, _, _ = station
    path = _endpoint(url, current)
    _shoot(wid, patch, serial)
    frame, = _ok(client.get(path+'?view=hints'))['frames']
    base = path+'/hint/'+frame['id']
    _change(client, path, 'hint_label', frame_id=frame['id'], label='smoke', region=area)
    token = _ok(client.get(base+'/context'))['confirmation']
    body = dict(confirmation=token)
    result = _ok(client.post(base+'/report', json=body))
    engine().dispose()
    assert _ok(client.post(base+'/report', json=body)) == result
    return frame['id'], result


@pytest.mark.parametrize('first, second, same', [
    (_LEFT, _RIGHT, False), (_LEFT, _LEFT, True), (_LEFT, None, False), (None, _LEFT, False),
])
def test_two_photos_require_the_same_reviewed_area(client, station, monkeypatch, first, second, same):
    wid, url, *_ = station
    a, original = _refer(client, station, monkeypatch, 13, first)
    b, next_report = _refer(client, station, monkeypatch, 14, second)
    assert next_report['linked'] is same
    assert (next_report['task_id'] == original['task_id']) is same
    with Session(engine()) as db:
        tasks = list(db.scalars(select(IndustryTask).filter_by(workspace_id=wid)))
        assert len(tasks) == (1 if same else 2)
    for key, result, serial in ((a, original, 13), (b, next_report, 14)):
        path = url+'/tasks/'+result['task_id']
        assert _ok(client.get(path))['urgent']
        assert client.get(path+'/reports/'+key+'/photo').content == _media(serial)
    if not same:
        assert client.get(url+'/tasks/'+original['task_id']+'/reports/'+b+'/photo').status_code == 404


@pytest.mark.parametrize('box, same, gap', [
    (_LEFT, True, None), (_RIGHT, False, None), (None, False, None),
    (_LEFT, False, 'before'), (_LEFT, False, 'after'), (_LEFT, False, 'previous_read'),
    (_LEFT, False, 'connection_lost'),
])
def test_automatic_alarm_after_operator_report_checks_area(client, station, monkeypatch, box, same, gap):
    from tests.test_fire_sampling import _due
    from generic_agents import industry_video_worker as worker
    wid, *_ = station
    _, report = _refer(client, station, monkeypatch, 13, _LEFT)
    _due(wid)
    alarm = dict(smoke_probability=.91, secondary_score=.90, alarm=True,
                 follow_up=True, category='alert', reason='疑似烟雾', box=box, follow_up_box=box)
    changed = dict(smoke_probability=.01, secondary_score=.01, alarm=False, follow_up=False,
                   category='clear', reason='镜头转向', view_changed=True)

    def submit(results):
        monkeypatch.setattr(worker, 'capture', lambda *a: [(now(), _media(14 if r is alarm else 15))
                                                         for r in results])
        monkeypatch.setattr(worker, 'infer', lambda *a: results)
        assert worker.watch_once(wid)

    if gap == 'previous_read':
        submit([changed])
        _due(wid)
    if gap == 'connection_lost':
        def outage(*args):
            raise ConnectionError()
        monkeypatch.setattr(worker, 'capture', outage)
        assert worker.watch_once(wid)
        assert station[2]()['issue']
        _due(wid)
    submit([changed, alarm] if gap == 'before' else [alarm, changed] if gap == 'after' else [alarm])
    video.process(wid)
    engine().dispose()
    with Session(engine()) as db:
        notice, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
        assert (notice.task_id == report['task_id']) is same
        assert db.get(IndustryTask, notice.task_id).urgent


def test_relabel_keeps_the_original_referral_and_breaks_association(client, station, monkeypatch):
    _, url, current, *_ = station
    key, first = _refer(client, station, monkeypatch, 13, _LEFT)
    path = url+'/tasks/'+first['task_id']
    public = _ok(client.get(path))['alert']['reports'][0]
    assert public['hint_region'] == _LEFT and not public.get('hint_region_changed')
    _change(client, _endpoint(url, current), 'hint_label', frame_id=key, label='smoke', region=_RIGHT)
    engine().dispose()
    public = _ok(client.get(path))['alert']['reports'][0]
    assert public['hint_region'] == _LEFT and public['hint_region_changed']
    _, second = _refer(client, station, monkeypatch, 14, _LEFT)
    assert not second['linked'] and second['task_id'] != first['task_id']


def test_adjacent_labels_cannot_move_the_dispatch_across_a_photo(client, station, monkeypatch):
    first, second, last = [_refer(client, station, monkeypatch, 13+i, [x, .1, x+.1, .2])[1]
                           for i, x in enumerate((.05, .075, .1))]
    assert second['linked'] and first['task_id'] == second['task_id']
    assert not last['linked'] and first['task_id'] != last['task_id']


@pytest.mark.parametrize('reason', ['legacy', 'restarted'])
def test_old_or_restarted_watch_keeps_its_own_referral(client, station, monkeypatch, reason):
    _, url, _, change, _ = station
    key, first = _refer(client, station, monkeypatch, 13, _LEFT)
    if reason == 'legacy':
        with Session(engine()) as db, db.begin():
            entry = db.scalar(select(IndustryIncident).filter_by(task_id=first['task_id']))
            row, = entry.reports
            entry.reports = [{**row, 'hint': {k: row['hint'][k] for k in ('grant_id','frame_id','sha','version')}}]
        public = _ok(client.get(url+'/tasks/'+first['task_id']))['alert']['reports'][0]
        assert public['hint_frame'] == key and 'hint_region' not in public
    else:
        _ok(change('stop'))
        _ok(change('start'))
    _, second = _refer(client, station, monkeypatch, 14, _LEFT)
    assert not second['linked'] and first['task_id'] != second['task_id']


def test_second_distinct_plume_in_one_photo_needs_its_own_confirmation(client, station, monkeypatch):
    wid, url, current, _, _ = station
    key, first = _refer(client, station, monkeypatch, 13, _LEFT)
    review = _endpoint(url, current)
    base = review+'/hint/'+key

    def move(area):
        _change(client, review, 'hint_label', frame_id=key, label='smoke', region=area)
        return _ok(client.get(base+'/context'))

    pending = move(_RIGHT)
    assert pending['report'] == first and pending['additional'] and pending['confirmation']
    with Session(engine()) as db:
        one, = db.scalars(select(IndustryTask).filter_by(workspace_id=wid))
        assert one.id == first['task_id']
    old = dict(confirmation=pending['confirmation'])
    adjusted = move([.055,.1,.155,.2])
    assert adjusted['report'] == first and not adjusted['confirmation'] and not adjusted.get('additional')
    assert client.post(base+'/report', json=old).status_code == 409
    payload = dict(confirmation=move(_RIGHT)['confirmation'])
    second = _ok(client.post(base+'/report', json=payload))
    assert not second['linked'] and first['task_id'] != second['task_id']
    engine().dispose()
    assert _ok(client.post(base+'/report', json=payload)) == second
    after = _ok(client.get(base+'/context'))
    assert after['report'] == second and not after['confirmation']
    assert after['related_reports'] == [dict(task_id=first['task_id'], region=_LEFT)]
    for result, area in ((first,_LEFT), (second,_RIGHT)):
        path = url+'/tasks/'+result['task_id']
        task = _ok(client.get(path))
        assert task['urgent'] and task['alert']['reports'][0]['hint_region'] == area
        assert client.get(path+'/reports/'+key+'/photo').content == _media(13)
        assert current.staff.get(path+'/reports/'+key+'/photo').status_code == 403
    again = move(_LEFT)
    assert again['report'] == first and not again['confirmation']
    assert again['related_reports'] == [dict(task_id=second['task_id'], region=_RIGHT)]
    with Session(engine()) as db:
        tasks = db.scalars(select(IndustryTask).filter_by(workspace_id=wid))
        assert {r.id for r in tasks} == {first['task_id'], second['task_id']}
