"""Exercise reservations through signed trial steps in a disposable database."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_preview
from generic_agents.db import engine
from generic_agents.forest_catalog import form_binding
from generic_agents.forest_operations import PACK
from generic_agents.industry_sheets import IndustrySheet
from generic_agents.industry_task_models import IndustryTask
from tests.test_forest_operations import VALID
from tests.test_industry_preview import URL, _body
from tests.test_industry_tasks import _command, _create, _post
from tests.test_setup_trial import _ok


@pytest.fixture
def make_trial(client, monkeypatch):
    # Supply synthetic confirmed flows in place of document classification.
    # Use the real source, release, membership, forms, locks and signed writes.
    body = _body(client)
    original = industry_preview._snapshot

    def synthetic(db, p, request):
        snapshot = original(db, p, request)
        actor = next(iter(snapshot['roles'].values()))
        flows = []
        for code, spec in PACK.items():
            steps = [dict(step, id=f's{index}', candidateKey=f'forest_{code}_{index}')
                     for index, step in enumerate(spec['steps'])]
            flows.append(dict(spec, key=code, steps=industry_preview._manual_steps(steps),
                              **form_binding({'steps': steps})))
        snapshot['businesses'] = flows
        snapshot['roles'] = {s['role']: actor for b in flows for s in b['steps']}
        return snapshot

    monkeypatch.setattr(industry_preview, '_snapshot', synthetic)

    def create(name='示例应用'):
        instance = _ok(client.post(URL, json={**body, 'name': name, 'request_id': str(uuid4())}))
        return URL + '/' + instance['id'] + '/tasks'

    return create


class Work:
    def __init__(self, client, base, code='equipment', *, parent=None, **overrides):
        self.client = client
        self.code = code
        self.values = {**VALID[code], 'equipment_id': 'BOOK-01', 'end_at': '2026-12-22T12:00', **overrides}
        command = _create(code, title=PACK[code]['name'], subject='示例作业班', description='',
                          parent_id=parent.row['id'] if parent else None)
        row = _ok(client.post(base, json=command))
        self.url = base + '/' + row['id']
        self.row = _post(client, self.url, row, 'accept')

    def inputs(self, **changes):
        fields = PACK[self.code]['steps'][len(self.row['history'])]['fields']
        values = {**self.values, **changes}
        return {f['key']: values[f['key']] for f in fields if values.get(f['key'])}

    def send(self, **changes):
        return self.client.post(self.url, json=_command(
            self.row, 'advance', answers=self.inputs(**changes), note='已核实本步记录'))

    def advance(self, **changes):
        self.row = _ok(self.send(**changes))
        if self.row['status'] == 'pending':
            self.row = _post(self.client, self.url, self.row, 'accept')
        return self

    def rejection(self, message, **changes):
        reply = self.send(**changes)
        assert reply.status_code == 422 and message in reply.json()['detail'], reply.text[:160]

    def suggest(self):
        return self.client.post(self.url + '/suggestion', json={
            'answers': self.inputs(), 'step_id': self.row['current_step_id'], 'version': self.row['version']})


def test_only_one_direct_issue_can_share_verified_production_slot(client, make_trial):
    base = make_trial()
    parent = Work(client, base, 'planting').advance().advance()
    issue = Work(client, base, parent=parent, equipment_id='ＢＯＯＫ-01').advance().advance()
    issue.rejection('生产单')
    parent.advance()
    different = Work(client, base, parent=parent, equipment_id='BOOK-02').advance().advance()
    different.rejection('生产单')
    issue.rejection('已安排', end_at='2026-12-22T11:30')
    issue.rejection('已安排', movement='调拨')
    assert _ok(issue.suggest())['suggestion']
    with Session(engine()) as db:
        saved = db.scalar(select(IndustrySheet).where(IndustrySheet.task_id == issue.row['id']))
        assert saved.equipment_id == 'book-01' and saved.start_at is None
    issue.advance()
    sibling = Work(client, base, parent=parent).advance().advance()
    sibling.rejection('重复领用')
    # Parent and child must still be able to submit their actual results.
    assert _ok(parent.suggest())['suggestion'] and _ok(issue.suggest())['suggestion']
    issue.advance().advance()
    sibling.rejection('重复领用')
    parent.advance().advance()
    assert _ok(client.get(parent.url))['status'] == 'completed'


def test_stop_survives_archive_until_signed_reinspection_and_application_isolation(client, make_trial):
    base = make_trial()
    planned = Work(client, base, 'harvest').advance().advance()
    failed = Work(client, base).advance().advance().advance().advance(return_check='故障停用')
    planned.rejection('停用')
    failed.advance(result='停用待修', maintenance='故障待处理', alternative='更换机具')
    assert failed.row['status'] == 'completed'
    engine().dispose()
    planned.rejection('停用')
    Work(client, make_trial('另一应用'), 'harvest').advance().advance().advance()
    repair = Work(client, base).advance()
    repair.rejection('停用')
    repair.advance(availability='故障').advance(movement='未出库', start_at=None, end_at=None)
    repair.advance(return_check='未出库', returned_at=None, machine_hours=None, usage=None)
    repair.rejection('复验记录', result='维保复验合格')
    repair.row = _post(client, repair.url, repair.row, 'save',
                       answers=repair.inputs(result='维保复验合格', maintenance='仅草稿'))
    planned.rejection('停用')
    repair.advance(result='维保复验合格', maintenance='已核实维保工单和复验单')
    engine().dispose()
    planned.advance()
    assert _ok(client.get(planned.url))['status'] == 'in_progress'


def test_normalized_id_rejected_early_race_and_early_return(client, make_trial):
    base = make_trial()
    issue = Work(client, base)
    for number in ('A' * 101, 'ß' * 51, 'BOOK\u200b-01'):
        issue.rejection('机具编号', equipment_id=number)
    issue.advance().advance()
    second = Work(client, base, equipment_id='book-01').advance().advance()
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda work: work.send(), (issue, second)))
    assert sorted(reply.status_code for reply in replies) == [200, 422]
    winner, loser = (issue, second) if replies[0].status_code == 200 else (second, issue)
    winner.row = _post(client, winner.url, _ok(client.get(winner.url)), 'accept')
    winner.advance(returned_at='2026-12-22T10:30')
    loser.rejection('已安排', start_at='2026-12-22T10:29')
    loser.advance(start_at='2026-12-22T10:30')
    winner.advance()
    assert winner.row['status'] == 'completed'


def test_production_fault_blocks_new_dispatch_not_actual_records_or_nonissue(client, make_trial):
    base = make_trial()
    scheduler = Work(client, base).advance().advance()
    fruit = Work(client, base, 'fruit').advance().advance().advance()
    fruit.advance(incident='设备故障', incident_note='记录并停止采收')
    scheduler.rejection('停用', start_at='2026-12-23T08:00', end_at='2026-12-23T12:00')
    scheduler.advance(movement='未出库', start_at=None, end_at=None)
    scheduler.advance(return_check='未出库', returned_at=None, machine_hours=None, usage=None)
    scheduler.advance(result='保留原状态', alternative='调整时段')
    fruit.advance(decision='更换设备')
    assert fruit.row['status'] == scheduler.row['status'] == 'completed'
    Work(client, base, 'planting').advance().advance().rejection('停用')


def test_legacy_malformed_number_can_close_without_claiming_a_slot(client, make_trial):
    work = Work(client, make_trial()).advance()
    # Old releases accepted an overlong identifier on their first step.
    with Session(engine()) as db:
        row = db.get(IndustryTask, work.row['id'])
        entry = row.history[0]
        row.history = [{**entry, 'answers': {**entry['answers'], 'equipment_id': 'X' * 101}}]
        db.scalar(select(IndustrySheet).where(IndustrySheet.task_id == row.id)).equipment_id = None
        db.commit()
    work.rejection('机具编号')
    work.advance(availability='不适用').advance(movement='未出库', start_at=None, end_at=None)
    work.advance(return_check='未出库', returned_at=None, machine_hours=None, usage=None)
    work.advance(result='保留原状态')
    assert work.row['status'] == 'completed'


def test_unreturned_overdue_equipment_cannot_be_rebooked_after_the_planned_end(client, make_trial, monkeypatch):
    from datetime import datetime
    from generic_agents import industry_dispatch

    monkeypatch.setattr(industry_dispatch, '_local', lambda: datetime(2026, 12, 22, 12, 1))
    base = make_trial()
    loan = Work(client, base).advance().advance().advance()
    another = Work(client, base, 'planting', start_at='2026-12-22T13:00',
                   end_at='2026-12-22T18:00').advance().advance()
    another.rejection('逾期未归还')
    loan.advance(returned_at='2026-12-22T12:10')
    another.advance()


def test_same_crew_across_manual_and_machine_work_and_touching_times(client, make_trial):
    base = make_trial()
    manual = Work(client, base, 'planting', equipment_id='', operator_name='东区Ａ班')
    manual.advance().advance().advance()
    harvest = Work(client, base, 'harvest', operator_name='东区a班', equipment_id='B').advance().advance()
    harvest.rejection('人员或班组')
    assert harvest.suggest().status_code == 422
    harvest.advance(start_at='2026-12-22T12:00', end_at='2026-12-22T14:00')
    other = Work(client, base, 'planting', operator_name='东区Ａ班', equipment_id='C',
                 start_at='2026-12-22T13:59', end_at='2026-12-22T15:00').advance().advance()
    other.rejection('人员或班组')
    other.rejection('人员或班组', equipment_id='')
    other.advance(operator_name='另一个班')


def test_same_crew_parallel_work_and_one_linked_issue(client, make_trial):
    base = make_trial()
    jobs = [Work(client, base, 'planting', operator_name='甲班', equipment_id=m).advance().advance()
            for m in ['A', 'B']]
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda job: job.send(), jobs))
    assert sorted(r.status_code for r in replies) == [200, 422]
    winner = jobs[0] if replies[0].status_code == 200 else jobs[1]
    winner.row = _post(client, winner.url, _ok(client.get(winner.url)), 'accept')
    same = Work(client, base, parent=winner, equipment_id=winner.values['equipment_id'], operator_name='甲班')
    same.advance().advance().advance()
    another = Work(client, base, equipment_id='C', operator_name='甲班').advance().advance()
    another.rejection('人员或班组')
    another.advance(movement='未出库', start_at=None, end_at=None)
