"""An upload is not a watch. Reconnects must neither lose nor re-date a smoke alarm."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_camera_reports as reports, industry_worker as alerts
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm, IndustryAutomation
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.models import Audit, Observation, VideoReadReservation, now
from tests.test_fire_alert_delay import _age
from tests.test_fire_obscured_evidence import picture
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


@pytest.fixture
def gateway(station, client):
    wid, url, current, change, _ = station
    _ok(change('stop'))
    with Session(engine()) as db:
        grant = db.get(IndustryObservationGrant, current()['grant_id'])
        pins = dict(source_id=grant.source_id, entity_id=grant.entity_id,
                    extractor_id=grant.extractor_id, release_id=grant.release_id)
        unbind = dict(**pins, version=grant.version, bound=False, source='camera',
                      metric='smoke_probability', threshold=grant.data['threshold'],
                      max_age_seconds=grant.data['max_age_seconds'])

    def make(shade, **changes):
        data = picture(shade)
        image = _ok(client.post('/api/evidence', content=data, headers={'content-type':'image/jpeg'}))
        return {**pins, 'observed_at': now().isoformat(), 'startup_mode':'automatic',
                'smoke_probability':.5, 'evidence_id':image['id'], 'sha256':image['sha256'],
                'request_id':str(uuid4()), **changes}

    return wid, url, make, unbind


def test_equal_capture_in_two_zones_retries_one_original_even_after_expiry(gateway, client, monkeypatch):
    wid, url, make, _ = gateway
    endpoint = url+'/camera-reports'
    at = now()
    first = make(38, observed_at=at.astimezone(timezone(timedelta(hours=8))).isoformat())
    saved = _ok(client.post(endpoint, json=first))
    retry = {**first, 'observed_at':at.isoformat()}
    monkeypatch.setattr(reports, 'now', lambda: at + timedelta(days=2))
    assert _ok(client.post(endpoint, json=retry)) == saved
    for change in [dict(smoke_probability=.91), dict(startup_mode='manual'),
                   dict(observed_at=(at+timedelta(microseconds=1)).isoformat())]:
        assert client.post(endpoint, json={**retry, **change}).status_code == 409
    assert client.post(endpoint, json=make(112)).status_code == 422
    with Session(engine()) as db:
        assert list(db.scalars(select(Observation.id).filter_by(workspace_id=wid))) == [saved['id']]


def test_automatic_inbox_alert_survives_queue_delay_and_isolated_from_fresh_signal(gateway, client, monkeypatch):
    wid, url, make, unbind = gateway
    endpoint = url+'/camera-reports'
    report = make(71)
    original = _ok(client.post(endpoint, json=report))['id']
    with monkeypatch.context() as patch:
        _age(patch)
        process(wid)
        engine().dispose()
        alerts.process_workspace(wid)
    alert, = _ok(client.get(url+'/alerts'))['items']
    assert '延迟' in alert['title']
    path = url+'/tasks/'+alert['id']
    evidence = _ok(client.get(path))['incident_evidence']
    assert not evidence['items'] and 'fusion' not in evidence
    frame, = evidence['late_frames']
    assert frame['frame'] == original and frame['observed_at'] == report['observed_at']
    with Session(engine()) as db:
        assert datetime.fromisoformat(frame['camera_received_at']) == db.get(Observation, original).created_at
        assert not db.scalar(select(VideoReadReservation.id).filter_by(workspace_id=wid))
        assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid, action='industry.video.frame'))
    link = path+'/frames/'+original
    assert client.get(link).content == picture(71)
    assert _ok(client.post(endpoint, json=report))['id'] == original
    fresh = _ok(client.post(endpoint, json=make(173)))['id']
    process(wid)
    active, = [i for i in _ok(client.get(url+'/alerts'))['items'] if i['id'] != alert['id']]
    live = _ok(client.get(url+'/tasks/'+active['id']))['incident_evidence']
    assert not live.get('late_frames')
    item, = live['items']
    assert item['frame'] == fresh and item['origin'] and item['camera_received_at']
    assert client.get(url+'/tasks/'+active['id']+'/frames/'+original).status_code == 404
    assert not _ok(client.get(path))['incident_evidence']['items']
    _ok(client.put(url+'/observation-grants', json=unbind))
    assert not _ok(client.get(path))['incident_evidence'].get('late_frames')
    assert client.get(link).status_code == 404


@pytest.mark.parametrize('case', ['manual', 'below', 'revoke', 'old', 'revision', 'altered', 'actor'])
def test_a_priority_flag_alone_never_authorizes_historical_delivery(gateway, client, monkeypatch, case):
    wid, url, make, unbind = gateway
    body = make(25, startup_mode='manual' if case=='manual' else 'automatic',
                smoke_probability=.49 if case=='below' else .8)
    ident = _ok(client.post(url+'/camera-reports', json=body))['id']
    if case == 'revoke':
        _ok(client.put(url+'/observation-grants', json=unbind))
    if case in ('old', 'revision', 'altered', 'actor'):
        with Session(engine()) as db, db.begin():
            audit = db.scalar(select(Audit).filter_by(workspace_id=wid, object_id=ident, action=reports._ACTION))
            if case == 'old':
                audit.data = {k:v for k,v in audit.data.items() if not k.startswith('gateway_')}
            elif case == 'revision':
                db.scalar(select(IndustryAutomation).filter_by(workspace_id=wid)).revision += 1
            elif case == 'actor':
                from generic_agents.models import Membership
                audit.actor_id = db.scalar(select(Membership.user_id).filter_by(workspace_id=wid)
                                           .where(Membership.user_id != audit.actor_id).limit(1))
            else:
                audit.data = {**audit.data, 'sha':'a'*64}
    _age(monkeypatch)
    process(wid)
    with Session(engine()) as db:
        assert db.get(Observation, ident).status == 'processed'
        assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))


def test_earlier_alarm_received_second_keeps_both_frames_without_reversing_latest(gateway, client):
    wid, url, make, _ = gateway
    older = make(23)
    newer = make(190)
    assert older['observed_at'] < newer['observed_at']
    signals = []
    for report in (newer, older):
        saved = _ok(client.post(url+'/camera-reports', json=report))['id']
        process(wid)
        signals.append(saved)
    engine().dispose()
    feed, = [f for f in _ok(client.get(url+'/operations'))['feeds'] if f['source'] == 'camera']
    assert feed['observed_at'] == newer['observed_at']
    items = _ok(client.get(url+'/alerts'))['items']
    assert len(items) == 2
    for alert in items:
        path = url+'/tasks/'+alert['id']
        evidence = _ok(client.get(path))['incident_evidence']
        item, = evidence['items']
        assert item['origin'] and not evidence.get('late_frames')
        index = signals.index(item['frame'])
        assert client.get(path+'/frames/'+signals[index]).content == picture([190,23][index])
        assert client.get(path+'/frames/'+signals[1-index]).status_code == 404
        assert '再次报警' not in alert['title']
        assert ('较早拍摄' in alert['title']) == bool(index)
