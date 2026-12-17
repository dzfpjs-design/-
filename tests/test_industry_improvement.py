"""Approved reminders change only the eligible new cases, never their findings."""
from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryWork
from generic_agents.industry_worker import process_app
from generic_agents.models import now
from tests.test_forest_agent_journeys import _answers, _complete, _publish
from tests.test_industry_object_recovery import _opinion
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _create, _operator, _post
from tests.test_setup_trial import _ok

_BASE = dict(miss=False, false_alarm=True, minutes=7, seconds=50, cost=1.5)


def _command(status, action, **kwargs):
    return dict(action=action, release=status['release'], request_id=str(uuid4()),
                reason='核实样点签收与原始记录', **kwargs)


def _case(data, key):
    return next(i for i in data['cases'] if i['id'] == key)


def _proposal(data, task, agent='perception'):
    return _command(data, 'propose', task_id=task['id'], agent=agent, trial_subject='北坡',
                    case_token=_case(data, task['id'])['token'], advice='对照上风向样点和前一日记录')


def _event(data, action, task=None, *, candidate=None, index=0):
    i = data['items'][index]
    command = _command(data, action, id=i['id'], version=i['version'])
    if task:
        command.update(task_id=task['id'], case_token=_case(data, task['id'])['token'],
                       baseline=_BASE, candidate={**_BASE, 'false_alarm': False, **(candidate or {})})
    return command


def _trial(owner, staff, account):
    operator, _, foreign = _operator(staff, account[2])
    release = _publish(owner, operator)
    path = URL + '/' + release['id'] + '/improvements'
    first = _complete(owner, staff, release, 'storm', '南坡')
    other = _complete(owner, staff, release, 'storm', '西坡')
    snapshot = _ok(staff.get(path))
    return release, path, first, other, snapshot, foreign


def test_improvement_review_scope_consumption_and_automatic_rollback(client, account):
    with TestClient(app) as staff:
        release, path, first, other, screen, foreign = _trial(client, staff, account)
        assert set(_case(screen, first['id'])['agents']) == {'business', 'perception', 'data'}
        proposal = _proposal(screen, first)
        assert staff.post(path, json={**proposal, 'release': 0}).status_code == 422
        assert staff.post(path, json={**proposal, 'case_token': 'f' * 64}).status_code == 409
        assert staff.post(path, json=proposal, headers={'X-Workspace-ID': foreign}).status_code == 404
        proposed = _ok(staff.post(path, json=proposal))
        assert _ok(staff.post(path, json=proposal)) == proposed
        assert staff.post(path, json={**proposal, 'reason': '另一次核实'}).status_code == 409
        assert client.post(path, json=_event(proposed, 'approve')).status_code == 409
        assert staff.post(path, json=_event(proposed, 'evaluate', other)).status_code == 403
        review = _ok(client.get(path))
        assert review['items'][0]['eligible'] == [other['id']]
        check = _event(review, 'evaluate', other)
        assert client.post(path, json={**check, 'candidate': {**_BASE, 'miss': True}}).status_code == 422
        checked = _ok(client.post(path, json=check))
        assert checked['items'][0]['checks'][0]['result'] == 'better'
        approve = _event(checked, 'approve')
        assert staff.post(path, json=approve).status_code == 403
        active = _ok(client.post(path, json=approve))
        assert active['items'][0]['state'] == 'active'
        offsite = _complete(client, staff, release, 'storm', '东坡')
        assert not any('improvement' in step for step in offsite['history'])
        tested = _complete(client, staff, release, 'storm', '北坡')
        trial, = [s for s in tested['history'] if 'improvement' in s]
        assert trial['agent'] == '多模感知智能体'
        assert trial['improvement'] == dict(agent='perception', advice=proposal['advice'])
        assert proposal['advice'] not in trial['note']
        engine().dispose()
        verified = _ok(client.get(path))
        assert verified['items'][0]['count'] == 1
        assert verified['items'][0]['eligible'] == [tested['id']]
        initial = _ok(client.post(path, json=_event(verified, 'evaluate', tested)))
        assert not initial['items'][0]['eligible']
        followup = _complete(client, staff, release, 'storm', '北坡')
        monitored = _ok(client.get(path))
        assert monitored['items'][0]['eligible'] == [followup['id']]
        comparison = _event(monitored, 'evaluate', followup, candidate={'minutes': 9})
        result = _ok(client.post(path, json=comparison))
        assert result['items'][0]['state'] == 'rolled_back'
        assert result['items'][0]['actions'] == []
        assert _ok(client.post(path, json=comparison)) == result
        repeated = _complete(client, staff, release, 'storm', '北坡')
        assert not any('improvement' in step for step in repeated['history'])
        route = path.removesuffix('/improvements') + '/tasks/' + tested['id']
        assert _ok(client.get(route))['history'] == tested['history']
        with Session(engine()) as db:
            receipts = [job.receipt for job in db.scalars(select(IndustryWork).filter_by(
                        task_id=tested['id'])) if 'improvement' in job.receipt]
            assert len(receipts) == 1 and receipts[0]['improvement']['proposal'] == active['items'][0]['id']


def test_preexisting_grouping_pause_expiry_and_rechecking_the_signed_source(client, account, monkeypatch):
    with TestClient(app) as staff:
        release, path, first, other, screen, _ = _trial(client, staff, account)
        base = path.removesuffix('/improvements') + '/tasks'
        duplicate = _complete(client, staff, release, 'storm', '西坡')
        related = _complete(client, staff, release, 'storm', '南坡')
        flow = next(b for b in release['businesses'] if b['sheet']['code'] == 'storm')
        prior = _ok(client.post(base, json=_create(flow['key'], title='北坡复查', subject='北坡',
                         release_id=release['release_id'], description=flow['trigger'])))
        _ok(staff.post(path, json=_proposal(screen, first, 'business')))
        proposed = _ok(client.get(path))
        assert related['id'] not in proposed['items'][0]['eligible']
        reviewed = _ok(client.post(path, json=_event(proposed, 'evaluate', other)))
        assert duplicate['id'] not in reviewed['items'][0]['eligible']
        approved = _ok(client.post(path, json=_event(reviewed, 'approve')))
        assert process_app(account[2], release['id'])
        route = base + '/' + prior['id']
        waiting = _ok(client.get(route))
        if not waiting['history']:
            signer = client if waiting['can_handle'] else staff
            received = _post(signer, route, waiting, 'accept')
            _post(signer, route, received, 'advance', answers=_answers(flow, 0), note='核实原记录')
            assert process_app(account[2], release['id'])
        old_step = _ok(client.get(route))['history'][0]
        assert old_step['agent'] == '业务智能体' and 'improvement' not in old_step
        paused = _ok(staff.post(path, json=_event(approved, 'pause')))
        assert paused['items'][0]['state'] == 'paused'
        assert client.post(path, json=_event(approved, 'pause')).status_code == 409
        assert staff.post(path, json=_event(paused, 'resume')).status_code == 403
        resumed = _ok(client.post(path, json=_event(paused, 'resume')))
        assert resumed['items'][0]['until'] == approved['items'][0]['until']
        _ok(client.post(base + '/' + first['id'] + '/object-review', json=_opinion(1, '东侧地界修订')))
        assert _ok(client.get(path))['items'][0]['state'] == 'superseded'
        assert staff.post(path, json=_proposal(screen, first, 'data')).status_code == 409
        updated = _ok(staff.get(path))
        _ok(staff.post(path, json=_proposal(updated, first, 'data')))
        second = _ok(client.get(path))
        checked = _ok(client.post(path, json=_event(second, 'evaluate', other)))
        active = _ok(client.post(path, json=_event(checked, 'approve')))
        expired = now() + timedelta(days=8)
        monkeypatch.setattr('generic_agents.industry_improvement.now', lambda: expired)
        assert next(i['state'] for i in _ok(client.get(path))['items']
                    if i['id'] == active['items'][0]['id']) == 'expired'


def test_deteriorating_holdout_cannot_be_approved_and_cap_preserves_previous_receipts(client, account):
    with TestClient(app) as staff:
        release, path, first, other, screen, _ = _trial(client, staff, account)
        _ok(staff.post(path, json=_proposal(screen, first, 'data')))
        proposal = _ok(client.get(path))
        worse = _ok(client.post(path, json=_event(proposal, 'evaluate', other, candidate={'cost': 1.6})))
        assert client.post(path, json=_event(worse, 'approve')).status_code == 409
        assert _ok(client.post(path, json=_event(worse, 'reject')))['items'][0]['state'] == 'rejected'
        _ok(staff.post(path, json=_proposal(screen, first, 'data')))
        current = _ok(client.get(path))
        evaluated = _ok(client.post(path, json=_event(current, 'evaluate', other)))
        active = _ok(client.post(path, json=_event(evaluated, 'approve')))
        for index in range(6):
            case = _complete(client, staff, release, 'storm', '北坡')
            reminders = [s for s in case['history'] if s.get('improvement')]
            assert len(reminders) == int(index < 5)
            if reminders:
                assert reminders[0]['agent'] == '数据管理智能体'
        result = _ok(client.get(path))
        assert result['items'][0]['count'] == 5
        assert len(result['items'][0]['eligible']) == 5
        assert _ok(client.post(path, json=_event(active, 'rollback')))['items'][0]['state'] == 'rolled_back'
