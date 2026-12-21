"""Same photo, one alarm, distinct primary and secondary areas. No production data."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_alarm_areas as areas, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.models import Audit
from tests.test_fire_continuity import alarms
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok

RIGHT = [.68, .36, .74, .41]
LEFT = [.28, .2, .31, .25]
MARKS = [dict(kind='primary', box=RIGHT), dict(kind='secondary', box=LEFT)]


def reading(**kwargs):
    return dict(dict(smoke_probability=.81, secondary_score=.92, box=RIGHT, secondary_box=LEFT,
                     alarm=True, follow_up=True, follow_up_box=RIGHT, category='alert', reason='疑似烟雾'), **kwargs)


@pytest.fixture
def observed(station, monkeypatch):
    wid, url, current, _, _ = station
    monkeypatch.setattr(worker, 'infer', lambda *args: [reading()])
    assert worker.watch_once(wid)
    process(wid)
    first = current()['frame']['signal']
    records = alarms(wid)
    assert list(records) == [first]
    return first, url+'/tasks/'+records[first]


def item(session, path, signal):
    body = _ok(session.get(path))
    return next(r for r in body['incident_evidence']['items'] if r.get('frame') == signal)


def test_one_alarm_reloads_in_both_sessions_without_creating_another_task(client, station, observed):
    wid, _, current, change, _ = station
    signal, path = observed
    assert item(client, path, signal)['smoke_regions'] == MARKS
    engine().dispose()
    assert item(current.staff, path, signal)['smoke_regions'] == MARKS
    assert item(client, path, signal)['smoke_regions'] == MARKS
    assert list(alarms(wid)) == [signal]
    _ok(change('stop'))
    assert 'smoke_regions' not in item(client, path, signal)


def test_changed_or_legacy_record_keeps_evidence_but_hides_areas(client, station, observed):
    signal, path = observed
    assert item(client, path, signal)['smoke_regions'] == MARKS
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Audit).filter_by(workspace_id=station[0], action='industry.video.frame',
                                               object_id=signal))
        row.data = dict(row.data, alarm_areas=[RIGHT, [.02, .1, .1, .3]])
    assert 'smoke_regions' not in item(client, path, signal)
    assert client.get(path+'/frames/'+signal).status_code == 200


def inputs():
    watch = SimpleNamespace(workspace_id='w', actor_id='u', channel_id='c', id='s',
                            data=dict(proof='p', automation='a', models=['m', 'n']))
    grant = SimpleNamespace(id='g', version=1, release_id='r', data={'threshold': .55})
    return watch, grant, 'signal', SimpleNamespace(id='photo', sha256='sha')


@pytest.mark.parametrize('fields', [
    dict(secondary_box=[.68,.35,.75,.4]), dict(secondary_box=[.60,.35,.66,.4]),
    dict(secondary_box=[.1,.1,.9,.9]), dict(secondary_box=None),
    dict(secondary_score=.54), dict(secondary_score=float('nan')), dict(secondary_score=True),
])
def test_close_broad_or_uncertain_second_region_only_shows_primary(fields):
    record = areas.capture(*inputs(), reading(**fields), datetime.now(timezone.utc))
    assert record['alarm_areas'] == [RIGHT]


@pytest.mark.parametrize('fields', [
    dict(secondary_box=LEFT, alarm=False), dict(box=None), dict(category='broad'), dict(adjacent={}),
    dict(observation_issue='stale'), dict(view_changed=True), dict(signal_missing=True),
    dict(view_check='unconfirmed'), dict(view_unverified=True), dict(picture_issue='unconfirmed'),
    dict(visibility='limited'), dict(visibility='unknown'),
    dict(follow_up_box=LEFT), dict(box=[None,0,1,1]),
])
def test_ineligible_photos_never_receive_overlays(fields):
    assert not areas.capture(*inputs(), reading(**fields), datetime.now(timezone.utc))


def test_blind_collection_and_wrong_evidence_never_receive_guidance():
    watch, grant, signal, photo = inputs()
    stamp = datetime.now(timezone.utc)
    record = areas.capture(watch, grant, signal, photo, reading(), stamp)
    video = dict(record, alarm_grant='g', category='alert', watch='s', box=RIGHT, secondary=.92)
    assert areas.checked(watch, grant, signal, dict(image='photo', sha='sha'), video) == MARKS
    for ref in (dict(image='different', sha='sha'), dict(image='photo', sha='changed')):
        assert not areas.checked(watch, grant, signal, ref, video)
    watch.data['sampling'] = dict(until='2099-01-01T00:00:00+00:00')
    assert not areas.capture(watch, grant, signal, photo, reading(), stamp)


@pytest.mark.parametrize('scenario', ['valid','other_source','restarted','missing','weak','supplement',
                                      'duplicate','stale','same_clock','not_origin','unavailable','reused_id'])
def test_first_latest_never_substitutes_another_view(scenario):
    from generic_agents.industry_incident_evidence import _mark_camera_pair
    ids = ['middle','latest','first']
    alarms = set(ids)
    frames = {key:dict(sha=key) for key in ids}
    items = [dict(frame=key,smoke_regions=MARKS) for key in ids]
    readings = [dict(observation_id=key,source='camera',source_id='a',entity_id='e',grant_id='grant',
                     grant_version=1,observed_at='2026-01-02T03:04:0'+str(sec)+'+00:00')
                for key,sec in zip(ids,(2,3,1))]
    if scenario=='other_source':
        readings[1]['source_id']='b'
    if scenario=='restarted':
        readings[1]['grant_version']=2
    if scenario=='missing':
        alarms.add('lost')
    if scenario=='weak':
        items[1].pop('smoke_regions')
    if scenario=='supplement':
        items[0]['supplement']=True
    if scenario=='duplicate':
        frames['latest']['sha']=frames['first']['sha']
    if scenario=='stale':
        readings[1]['review_only']='历史'
    if scenario=='same_clock':
        readings[1]['observed_at']=readings[0]['observed_at']
    if scenario=='unavailable':
        readings[0]['view_changed']=True
    if scenario=='reused_id':
        readings[0]['observation_id']='first'
    _mark_camera_pair(items,readings,frames,alarms,'middle' if scenario=='not_origin' else 'first')
    assert [v['frame'] for v in items if v.get('same_camera_pair')] == (
        ['latest','first'] if scenario=='valid' else [])
    assert [i.get('same_camera_order') for i in items] == (
        [2,3,1] if scenario=='valid' else [None,None,None])
