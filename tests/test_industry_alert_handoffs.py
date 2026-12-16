"""Smoke reports coalesce by place and time. Signing remains a personal action."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_incidents, industry_worker
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.models import Audit
from tests.test_industry_automation import smoke_app
from tests.test_industry_preview import URL
from tests.test_industry_task_versions import _update
from tests.test_industry_tasks import _command, _create, _inbox, _operator, _post
from tests.test_setup_trial import _ok


def _report(release, subject='北区', note='山腰有白烟'):
    return _create(release['businesses'][0]['key'], title='疑似烟雾', subject=subject,
                   description=note, release_id=release['release_id'])


def test_concurrent_reports_merge_once_per_request_and_stay_local(client, monkeypatch):
    release = smoke_app(client)
    base = URL + '/' + release['id'] + '/tasks'
    a, b = _report(release), _report(release, note='巡护人员看到烟带')
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [pool.submit(client.post, base, json=report) for report in (a, a, b, b)]
    rows = [_ok(f.result()) for f in results]
    assert len({r['id'] for r in rows}) == 1
    assert sum(bool(r.get('report_added')) for r in rows) == 2
    engine().dispose()
    row, = _inbox(client, base)['items']
    assert row['urgent'] and row['alert']['waiting']
    assert sorted(r['note'] for r in row['alert']['reports']) == sorted([a['description'], b['description']])
    assert client.post(base, json={**a, 'description': '修改原请求'}).status_code == 409
    south = _ok(client.post(base, json=_report(release, subject='南区')))
    assert south['id'] != row['id']
    later = datetime.fromisoformat(row['created_at']) + timedelta(minutes=15, seconds=1)
    monkeypatch.setattr(industry_incidents, 'now', lambda: later)
    fresh = _ok(client.post(base, json=_report(release)))
    assert fresh['id'] not in (row['id'], south['id'])
    assert _ok(client.post(base, json=a))['id'] == row['id']
    assert len(_inbox(client, base)['items']) == 3


def test_overdue_signatures_are_independent_and_never_delegated(client, account, monkeypatch):
    ws = account[2]
    with TestClient(app) as duty:
        operator, _, foreign = _operator(duty, ws)
        first = smoke_app(client)
        first['roles']['值班人员']['user_id'] = operator
        release = _ok(_update(client, first))
        root = URL + '/' + release['id']
        row = _ok(client.post(root + '/tasks', json=_report(release)))
        path = root + '/tasks/' + row['id']

        def alerts(user):
            return _ok(user.get(root + '/alerts'))['items']

        def tick_at(when):
            with monkeypatch.context() as clock:
                for module in (industry_worker, industry_incidents):
                    clock.setattr(module, 'now', lambda: when)
                return industry_worker.process_app(ws, release['id'])

        def expire(task, expected_count):
            deadline = datetime.fromisoformat(task['alert']['started_at']) + timedelta(minutes=2)
            assert datetime.fromisoformat(task['alert']['deadline_at']) == deadline
            assert not tick_at(deadline - timedelta(seconds=1))
            assert tick_at(deadline)
            engine().dispose()
            assert not tick_at(deadline + timedelta(seconds=30))
            notice, = alerts(client)
            assert notice['alert']['escalated'] and notice['alert']['recipient_count'] == 1
            with Session(engine()) as db:
                events = db.scalars(select(Audit).filter_by(
                    workspace_id=ws, object_id=row['id'], action='industry.alert.escalated')).all()
                assert len(events) == expected_count
                assert {event.data['step_id'] for event in events} == set(step_ids)
            return notice

        assert alerts(duty)[0]['can_handle']
        assert duty.get(root + '/alerts', headers={'X-Workspace-ID': foreign}).status_code == 404
        assert row['alert']['stage'] == 'intake'
        step_ids = [row['current_step_id']]
        assert not expire(row, 1)['can_handle']
        assert client.post(path, json=_command(row, 'accept')).status_code == 403
        signed = _post(duty, path, row, 'accept')
        assert signed['alert']['received_at']
        assert not alerts(duty) and not alerts(client)
        dispatched = _post(duty, path, signed, 'advance', note='收到报告，请安排核查')
        assert dispatched['alert']['stage'] == 'dispatch' and not dispatched['alert']['escalated']
        assert not alerts(duty)
        step_ids.append(dispatched['current_step_id'])
        assert expire(dispatched, 2)['can_handle']
        assert duty.post(path, json=_command(dispatched, 'accept')).status_code == 403
        _post(client, path, dispatched, 'accept')
        engine().dispose()
        assert not alerts(client)
        saved = _ok(client.get(path))
        assert saved['alert']['received_at'] == signed['alert']['received_at']
        assert len([e for e in saved['alert']['timeline'] if '超时升级' in e['label']]) == 2


def test_disabled_assignee_does_not_silence_existing_alert(client, account, monkeypatch):
    from generic_agents.models import User

    ws = account[2]
    with TestClient(app) as duty:
        operator, _, _ = _operator(duty, ws)
        first = smoke_app(client)
        first['roles']['值班人员']['user_id'] = operator
        release = _ok(_update(client, first))
        root = URL + '/' + release['id']
        row = _ok(client.post(root + '/tasks', json=_report(release)))
        with Session(engine()) as db, db.begin():
            db.get(User, operator).active = False
        for module in (industry_worker, industry_incidents):
            monkeypatch.setattr(module, 'now', lambda: datetime.fromisoformat(row['alert']['deadline_at']))
        assert industry_worker.process_app(ws, release['id'])
        assert not industry_worker.process_app(ws, release['id'])
        notice, = _ok(client.get(root + '/alerts'))['items']
        assert notice['alert']['escalated'] and not notice['can_handle']
        assert notice['version'] == row['version']
