"""Published agents may carry facts only from the explicitly reviewed parent task."""
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryWork
from generic_agents.industry_worker import process_app
from tests.test_forest_agent_journeys import _complete, _publish
from tests.test_industry_object_recovery import _opinion
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _create, _operator, _post
from tests.test_setup_trial import _ok


@pytest.fixture
def case(client, account):
    workspace = account[2]
    with TestClient(app) as staff:
        operator, _, _ = _operator(staff, workspace)
        release = _publish(client, operator)
        tasks = URL + '/' + release['id'] + '/tasks'

        def open_child(code, description, *, linked=True):
            flow = next(b for b in release['businesses'] if b['sheet']['code'] == code)
            upstream = 'storm' if code == 'tending' else 'tending'
            source = _complete(client, staff, release, upstream, '北坡小班')
            task = _create(flow['key'], release_id=release['release_id'], subject=source['subject'],
                           title=flow['name'], description=description, parent_id=source['id'] if linked else None)
            row = _ok(client.post(tasks, json=task))
            path = tasks + '/' + row['id']

            def run():
                assert process_app(workspace, release['id'])
                return _ok(client.get(path))

            return run, path, source, tasks + '/' + source['id'] + '/object-review'

        yield open_child


_TENDING = '树种与立地条件：低坡混交林\n本期培育目标：促进天然更新'
_PLANTING = '批准面积（亩）：16\n种苗或草种及验收要求：杉木，按批准标准验收'


def test_approved_parent_supplies_only_its_fields(client, case):
    run, path, source, _ = case('tending', _TENDING)
    keys = {'history'}
    current = _ok(client.get(path))
    origin = current['object_record']
    assert set(origin['suggested']) == keys
    engine().dispose()
    result = run()
    first, = result['history']
    assert first['agent'] == '数据管理智能体' and '沿用' in first['note']
    assert {k:first['answers'][k] for k in keys} == origin['suggested']
    assert first['answers']['goal'] == '促进天然更新'
    engine().dispose()
    assert _ok(client.get(path))['history'][0] == first
    with Session(engine()) as db:
        work = db.scalar(select(IndustryWork).filter_by(task_id=current['id'], step_id=first['step_id']))
        assert work.state == 'complete' and not work.supplied
        assert work.receipt['source_review'] == origin['origin_token']
        assert work.receipt['experience_id'] == source['id']


@pytest.mark.parametrize('extra', ['', '批准作业范围：另一片林地', '批准计划编号：甲\n批准计划编号：甲'])
def test_ambiguous_input_waits_for_signed_correction(client, case, extra):
    run, path, _, _ = case('planting', _PLANTING + '\n' + extra)
    waiting = run()
    assert not waiting['history'] and waiting['automation']['state'] == 'needs_input'
    assert '核对' in waiting['automation']['message']
    assert not waiting['object_record']['suggested']
    assert waiting['object_record']['source_plan']['title'] == waiting['parent']['title']
    accepted = _post(client, path, waiting, 'accept')
    data = dict(plan_ref='经核对的计划编号', scope='北坡二号地', planned_area='16', standard='按修订规定验收')
    _post(client, path, accepted, 'advance', origin_token=waiting['object_record']['origin_token'],
          answers=data, note='对照原件补充')
    first, = run()['history']
    assert first['answers'] == data
    assert '对照原件补充' in first['note'] and '沿用' not in first['note']


@pytest.mark.parametrize('withdraw', [False, True])
def test_changed_or_withdrawn_review_never_auto_fills_old_plan(client, case, withdraw):
    run, _, _, review = case('planting', _PLANTING)
    _ok(client.post(review, json=_opinion(1, '核查后调整批准边界', withdraw=withdraw)))
    result = run()
    assert not result['history'] and result['automation']['state'] == 'needs_input'
    assert '来源' in result['automation']['message']


@pytest.mark.parametrize('linked,missing', [(True, '本期培育目标'), (False, '档案来源与历次措施')])
def test_no_goal_inference_or_same_name_matching(case, linked, missing):
    run, _, _, _ = case('tending', '树种与立地条件：杉木林' if linked else _TENDING, linked=linked)
    current = run()
    assert not current['history'] and current['automation']['state'] == 'needs_input'
    assert current['automation']['missing'] == [missing]


@pytest.mark.parametrize('history', ['其他来源', '其他来源\n档案来源与历次措施：另一份档案'])
def test_conflicting_parent_history_requires_review(case, history):
    run, _, _, _ = case('tending', _TENDING+'\n档案来源与历次措施：'+history)
    result = run()
    assert not result['history'] and result['automation']['state'] == 'needs_input'
    assert '核对' in result['automation']['message']
