"""Smoke reports coalesce by place and time. Signing remains a personal action."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_incidents, industry_worker
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryIncident
from generic_agents.models import Audit
from tests.test_forest_agent_journeys import _complete, _publish
from tests.test_industry_automation import smoke_app
from tests.test_industry_preview import URL
from tests.test_industry_task_versions import _update
from tests.test_industry_tasks import _command, _create, _inbox, _operator, _post
from tests.test_setup_trial import _ok


def _report(release, subject='北区', note='山腰有白烟'):
    return _create(release['businesses'][0]['key'], title='疑似烟雾', subject=subject,
                   description=note, release_id=release['release_id'])


def test_related_smoke_keeps_each_authorized_origin_without_dispatching_twice(client, account):
    with TestClient(app) as staff:
        operator, _, _ = _operator(staff, account[2])
        release = _publish(client, operator)
        risk = _complete(client, staff, release, 'risk', '东岭')
        base = URL + '/' + release['id'] + '/tasks'
        smoke = next(b for b in release['businesses'] if b['sheet']['code'] == 'smoke')

        def report(text, **kw):
            return _create(smoke['key'], subject='东岭', title='东岭烟雾', description=text,
                           release_id=release['release_id'], **kw)

        row = _ok(client.post(base, json=report('巡护员首先发现烟点')))
        # An existing match cannot bypass parent access, handoff or dossier validity.
        assert client.post(base, json=report('无关联资格', parent_id=row['id'])).status_code == 422
        assert client.post(base, json=report('未审核的档案', object_ref=row['id'])).status_code == 409
        for key in ('parent_id', 'object_ref'):
            body = report('补充火险预判记录', **{key: risk['id']})
            for _ in range(2):
                linked = _ok(client.post(base, json=body))
                assert linked['id'] == row['id'] and linked['report_added']
        engine().dispose()
        alerts = _ok(client.get(base.removesuffix('/tasks') + '/alerts'))
        assert alerts['total'] == 1 and alerts['items'][0]['id'] == row['id']
        saved = _ok(client.get(base + '/' + row['id']))
        assert len(saved['alert']['reports']) == 3 and risk['id'] not in str(saved['alert']['reports'])
        with Session(engine()) as db:
            reports = db.scalar(select(IndustryIncident.reports).where(IndustryIncident.task_id == row['id']))
            assert reports[1]['parent_id'] == reports[2]['object_ref'] == risk['id']

        # Same printed place, separate dossiers. The first incident acquired
        # its origin through a later referral, not at initial report time.
        other = _complete(client, staff, release, 'risk', '东岭')
        second = _ok(client.post(base, json=report('同名地块另有烟点', object_ref=other['id'])))
        assert second['id'] != row['id'] and second['alert']['stage'] == 'intake'
        third = _complete(client, staff, release, 'risk', '东岭')
        third_case = _ok(client.post(base, json=report('第三块地有烟点', parent_id=third['id'])))
        assert third_case['id'] not in (row['id'], second['id'])
        engine().dispose()
        for key, origin, case in (('object_ref', risk, row), ('parent_id', other, second),
                                  ('object_ref', third, third_case)):
            same = _ok(client.post(base, json=report('补报烟点', **{key: origin['id']})))
            assert same['id'] == case['id'] and same['report_added']
        plain = _ok(client.post(base, json=report('无档案补报')))
        assert plain['report_added']
        assert _ok(client.get(base.removesuffix('/tasks') + '/alerts'))['total'] == 3


def test_latest_alarm_reaches_duty_officer_even_when_first_page_is_full(client):
    release = smoke_app(client)
    root = URL + '/' + release['id']
    tasks = [_ok(client.post(root + '/tasks', json=_report(release, subject=f'东区第{i}号林班')))
             for i in range(21)]
    engine().dispose()
    page = _ok(client.get(root + '/alerts'))
    assert page['more'] and page['total'] == 21 and page['offset'] == 0
    assert [t['id'] for t in page['items']] == [t['id'] for t in tasks[:20]]
    assert page['recent']['id'] == tasks[-1]['id']
    tail = _ok(client.get(root + '/alerts?offset=20'))
    assert tail['items'] == [page['recent']] and not tail['more']
    assert _ok(client.get(root + '/alerts?offset=40')) == tail
    assert client.get(root + '/alerts?offset=-1').status_code == 422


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
