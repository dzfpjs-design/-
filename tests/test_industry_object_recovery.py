"""A changed field decision must never silently authorize work queued under an older one."""
from datetime import timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_objects
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryWork
from generic_agents.industry_worker import process_app
from generic_agents.models import Audit, now
from tests.test_forest_agent_journeys import _complete, _publish
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _create, _operator, _post
from tests.test_setup_trial import _ok


def _opinion(version, note, *, withdraw=False):
    day = now().astimezone(timezone(timedelta(hours=8))).date()
    return dict(request_id=str(uuid4()), version=version, note=note, withdrawn=withdraw,
                reason='对照二次踏查记录及附图', until=(day + timedelta(days=1)).isoformat())


def _new_plan(release, source):
    flow = next(b for b in release['businesses'] if b['sheet']['code'] == 'tending')
    return _create(flow['key'], release_id=release['release_id'], parent_id=source['id'],
                   subject=source['subject'], title='倒伏林木修复计划', description='核对灾损清单后拟定修复安排。')


def test_archive_corrections_survive_reconnect_and_withdrawn_or_expired_opinions_cannot_transfer(
        client, account, monkeypatch):
    with TestClient(app) as staff:
        operator, _, foreign = _operator(staff, account[2])
        release = _publish(client, operator)
        root = URL + '/' + release['id']
        tasks = root + '/tasks'
        source = _complete(client, staff, release, 'storm', '山脊北侧小班')
        path = tasks + '/' + source['id']
        review = path + '/object-review'
        plan = _new_plan(release, source)

        def lookup():
            return _ok(client.post(root + '/objects', json={'subject': source['subject']}))['items']

        original = source['object_record']['current']
        assert source['object_record']['editable']
        assert not _ok(staff.get(path))['object_record']['editable']
        revise = _opinion(1, '修复范围调整为倒伏区北侧')
        assert staff.post(review, json=revise).status_code == 403
        assert staff.post(review, json=revise, headers={'X-Workspace-ID': foreign}).status_code == 404
        changed = _ok(client.post(review, json=revise))
        assert changed['current']['note'] == revise['note']
        assert changed['revisions'] == [original, changed['current']]
        engine().dispose()
        assert _ok(client.post(review, json=revise)) == changed
        assert client.post(review, json={**revise, 'note': '改用南侧'}).status_code == 409
        assert client.post(review, json=_opinion(1, '过期页面提交')).status_code == 409
        recovered = _ok(client.get(path))
        assert recovered['object_record'] == changed and recovered['history'] == source['history']
        assert lookup()[0]['latest'] == changed['current']
        with Session(engine()) as db:
            event, = db.scalars(select(Audit).filter_by(workspace_id=account[2], object_id=source['id'],
                                                        action='industry.object.reviewed')).all()
            assert event.data['revision'] == 2

        take_back = _opinion(2, '边界仍需复测，暂停引用', withdraw=True)
        assert staff.post(review, json=take_back).status_code == 403
        removed = _ok(client.post(review, json=take_back))
        assert not removed['valid'] and 'tending' not in removed['follow']
        assert not lookup() and client.post(tasks, json=plan).status_code == 409
        renewed = _ok(client.post(review, json=_opinion(3, '已按复测界线确认')))
        assert renewed['valid'] and 'tending' in renewed['follow']
        assert len(renewed['revisions']) == 4
        future = now() + timedelta(days=2)
        with monkeypatch.context() as clock:
            clock.setattr(industry_objects, 'now', lambda: future)
            expired = _ok(client.get(path))['object_record']
            assert expired['revisions'] == renewed['revisions'] and not expired['valid']
            assert 'tending' not in expired['follow'] and not lookup()
            assert client.post(tasks, json=plan).status_code == 409

        # A non-admin who actually signed the final inspection may revise it.
        planting = _complete(client, staff, release, 'planting', '河谷补植地块')
        inspector = tasks + '/' + planting['id'] + '/object-review'
        edited = _ok(staff.post(inspector, json=_opinion(1, '追加春季成活调查')))
        assert edited['current']['role'] == '质量核验员'
        closed = _ok(staff.post(inspector, json=_opinion(2, '先复查样方', withdraw=True)))
        assert not closed['valid'] and closed['current']['withdrawn']


def test_queued_agent_rechecks_upstream_and_returns_supplied_facts_for_new_signature(client, account):
    with TestClient(app) as staff:
        operator, _, _ = _operator(staff, account[2])
        release = _publish(client, operator)
        tasks = URL + '/' + release['id'] + '/tasks'
        source = _complete(client, staff, release, 'storm', '河岸小班')
        review = tasks + '/' + source['id'] + '/object-review'
        case = _ok(client.post(tasks, json=_new_plan(release, source)))
        path = tasks + '/' + case['id']
        ws = account[2]

        def read():
            return _ok(client.get(path))

        def run():
            assert process_app(ws, release['id'])
            return read()

        current = run()
        assert current['automation']['state'] == 'needs_input'
        old = current['object_record']['origin_token']
        fields = {'stand': '低坡混交林', 'goal': '促进天然更新', **current['object_record']['suggested']}
        accepted = _post(client, path, current, 'accept')
        queued = _post(client, path, accepted, 'advance', origin_token=old, answers=fields, note='保留现场记录')
        assert queued['automation']['state'] == 'queued'

        for revision, withdraw in [(1, True), (3, False)]:
            # Change the source *after* the operator hands off and before the worker reads it.
            opinion = _opinion(revision, '暂停作业' if withdraw else '修复界线向北调整', withdraw=withdraw)
            _ok(client.post(review, json=opinion))
            engine().dispose()
            blocked = run()
            assert blocked['automation']['state'] == 'needs_input'
            assert '来源' in blocked['automation']['message'] and not blocked['history']
            assert not process_app(ws, release['id'])
            reopened = _post(client, path, blocked, 'accept')
            draft = read()
            assert draft['answers'] == fields and draft['note'] == '保留现场记录'
            assert draft['draft_basis']['origin_token'] == old
            stale = _command(reopened, 'advance', origin_token=old)
            assert client.post(path, json=stale).status_code == 409
            if withdraw:
                assert not draft['object_record']['suggested']
                _ok(client.post(review, json=_opinion(revision + 1, '重新核定修复边界')))
            refreshed = read()
            fresh = refreshed['object_record']['origin_token']
            assert fresh and fresh != old
            assert client.post(path, json=stale).status_code == 409
            assert client.post(path, json=_command(reopened, 'advance')).status_code == 409
            fields = {**fields, **refreshed['object_record']['suggested']}
            queued = _post(client, path, refreshed, 'advance', origin_token=fresh, answers=fields)
            assert queued['automation']['state'] == 'queued'
            old = fresh

        completed = run()
        assert len(completed['history']) == 1
        assert '修复界线向北调整' in completed['history'][0]['answers']['history']
        with Session(engine()) as db:
            work = db.scalar(select(IndustryWork).filter_by(workspace_id=ws, task_id=case['id'],
                                                            step_id=case['current_step_id']))
            assert work.state == 'complete'
            assert work.receipt['source_review'] == old and work.receipt['experience_id'] == source['id']
