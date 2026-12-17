"""Checks are derived from signed records, never from public references or UI counters."""
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAutomation
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_worker import process_app
from generic_agents.models import Capability, User, now
from tests.test_forest_agent_journeys import _publish
from tests.test_industry_observation import _app, _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _create, _operator, _post
from tests.test_setup_trial import _ok


def test_operation_checks_require_a_current_authorized_reading(client):
    release = _app(client)
    p, api, grant, task = _sources(client, release)
    base = URL + '/' + release['id']
    result = client.get(base + '/operations')
    assert 'no-store' in result.headers['cache-control'].split(', ')
    initial = _ok(result)
    assert initial['feeds'] == [] and initial['worker'] == 'unseen'
    assert initial['activity']['median_seconds'] is None
    _ingest(client, grant, {'smoke_concentration': 70})
    _ok(client.put(api, json=grant))

    def check():
        return _ok(client.get(base + '/operations'))

    _ingest(client, grant, {'smoke_concentration': 80}, age=600)
    assert check()['feeds'][0]['state'] == 'missing'
    _ingest(client, grant, {'smoke_concentration': -1}, age=3)
    assert check()['feeds'][0]['state'] == 'invalid_metric'
    _ingest(client, grant, {'smoke_concentration': 70}, mode='manual')
    engine().dispose()
    feed, = check()['feeds']
    assert feed['state'] == 'current' and feed['subject'] == task.subject and feed['observed_at']
    assert check()['activity']['created'] == 0
    with Session(engine()) as db, db.begin():
        opt = db.scalar(select(IndustryAutomation).filter_by(app_id=release['id']))
        opt.checked_at = now() - timedelta(minutes=5)
        db.get(Capability, grant['source_id']).version += 1
    latest = check()
    assert latest['worker'] == 'late'
    assert latest['feeds'][0]['state'] == 'invalid'
    assert task.subject not in str(latest['feeds'])
    assert grant['source_id'] not in str(latest)
    settings = _ok(client.get(base + '/automation'))
    _ok(client.post(base + '/automation', json=dict(enabled=False, revision=settings['revision'])))
    assert check()['worker'] == 'paused'


def test_operation_review_distinguishes_reporting_from_incidents(client, account):
    with TestClient(app) as field:
        actor, _, foreign = _operator(field, account[2])
        release = _publish(client, actor)
        base = URL + '/' + release['id']
        path = base + '/operations'
        assert field.get(path).status_code == 403
        assert field.get(path, headers={'X-Workspace-ID': foreign}).status_code in (403, 404)
        initial = _ok(client.get(path))
        assert initial['staff']['people'] == 2 and initial['staff']['admins'] == 1
        key = next(b['key'] for b in release['businesses'] if b['sheet']['code'] == 'smoke')
        for title in ('东岭烟点', '山腰白烟'):
            row = _ok(client.post(base + '/tasks', json=_create(key, title=title, subject='东岭')))
        with Session(engine()) as db, db.begin():
            db.get(IndustryTask, row['id']).created_at = now() - timedelta(minutes=4)
        process_app(account[2], release['id'])
        pending = _ok(client.get(path))
        assert pending['worker'] == 'recent'
        assert pending['activity']['escalated'] == pending['activity']['smoke_count'] == 1
        item, = pending['activity']['items']
        assert item['id'] == row['id'] and item['status'] == 'overdue'
        assert pending['activity']['median_seconds'] is None
        _post(field, base + '/tasks/' + row['id'], row, 'accept')
        engine().dispose()
        signed = _ok(client.get(path))
        assert signed['activity']['received'] == 1
        assert 239 <= signed['activity']['median_seconds'] <= 320
        assert signed['activity']['items'][0]['status'] == 'in_progress'
        with Session(engine()) as db, db.begin():
            db.get(User, actor).active = False
        unavailable = _ok(client.get(path))
        assert unavailable['worker'] == 'blocked'
        assert '值班人员' in unavailable['staff']['inactive']
        assert actor not in str(unavailable)
