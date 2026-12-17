"""Compare a real signed job and patrol without dispatching any equipment."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.forest_ecology import PACK
from generic_agents.industry_permits import _covered, _ring
from tests import test_industry_booking as jobs
from tests.test_industry_booking import make_trial
from tests.test_industry_tasks import _create, _operator, _post
from tests.test_setup_trial import _ok


APPROVED = [['117', '24'], ['118', '24'], ['118', '25'], ['117', '25']]
INSIDE = [['117.1', '24.1'], ['117.5', '24.1'], ['117.5', '24.5']]


@pytest.fixture
def flows(make_trial, monkeypatch):
    monkeypatch.setattr(jobs, 'PACK', {'harvest': jobs.PACK['harvest'], 'patrol': PACK['patrol']})
    return make_trial


def _job(client, base):
    job = jobs.Work(client, base, 'harvest')
    assert not _ok(client.get(job.url + '/permits'))['can_write']
    return job.advance()


def _register(job, **changes):
    return {**dict(action='register', number='林批〔甲〕3号', start='2026-12-01', end='2026-12-31',
                   verified=True, boundary=APPROVED, request_id=str(uuid4()), revision=0,
                   version=job.row['version']), **changes}


def _patrol(client, base, subject='示例作业班'):
    row = _ok(client.post(base, json=_create('patrol', subject=subject)))
    path = base+'/'+row['id']
    row = _post(client, path, row, 'accept')
    return path+'/permits', row


def _check(row, permit, **changes):
    return {**dict(action='compare', permit_id=permit, observed='2026-12-31', boundary=INSIDE,
                   request_id=str(uuid4()), revision=0, version=row['version']), **changes}


def test_immutable_comparisons_are_evidence_not_a_decision(client, flows):
    base = flows()
    job = _job(client, base)
    path = job.url+'/permits'
    record = _register(job)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _ok(client.post(path, json=record)), range(2)))
    assert results[0] == results[1] and results[1]['revision'] == 1
    assert client.post(path, json={**record, 'number': '其他'}).status_code == 409
    # Add a distinct document for the very same object and explicitly select the original.
    another = _job(client, base)
    _ok(client.post(another.url+'/permits', json=_register(another, number='其他批文')))
    patrol, row = _patrol(client, base)
    options = _ok(client.get(patrol))['candidates']
    assert len(options) == 2
    entry, = [v for v in options if v['task_id'] == job.row['id']]
    token = entry['id']
    for idx, (day, shape, location, timing) in enumerate([
        ('2026-12-01', APPROVED, '范围内', '有效期内'),
        ('2026-12-31', INSIDE, '范围内', '有效期内'),
        ('2027-01-01', INSIDE, '范围内', '已过期'),
        ('2026-11-30', INSIDE, '范围内', '尚未生效'),
        (None, [], '资料不足', '资料不足'),
        ('2026-12-22', INSIDE+[['116.9', '24.4']], '越界', '有效期内'),
    ]):
        command = _check(row, token, revision=idx, observed=day, boundary=shape)
        data = _ok(client.post(patrol, json=command))
        item = data['history'][0]
        assert (item['position'], item['timing']) == (location, timing)
        assert item['permit']['number'] == record['number']
    assert client.post(patrol, json=_check(row, token)).status_code == 409
    assert _ok(client.get(patrol.removesuffix('/permits')))['version'] == row['version']
    amendment = _register(job, revision=1, number='更正后编号', reason='核对纸质原件')
    _ok(client.post(path, json=amendment))
    engine().dispose()
    current = _ok(client.get(patrol))
    assert len(current['history']) == 6
    assert not current['history'][0]['permit']['current']
    assert current['history'][0]['permit']['number'] == record['number']
    assert client.post(patrol, json=_check(row, token, revision=6)).status_code == 409
    correction, = [v for v in current['candidates'] if v['task_id'] == job.row['id']]
    withdraw = dict(action='withdraw', revision=2, version=job.row['version'],
                    reason='收到撤销通知', request_id=str(uuid4()))
    _ok(client.post(path, json=withdraw))
    assert client.post(patrol, json=_check(row, correction['id'], revision=6)).status_code == 409
    assert _ok(client.get(patrol))['candidates'][0]['task_id'] == another.row['id']


def test_only_explicit_current_document_from_visible_parcel_can_be_used(client, flows, account):
    base = flows()
    job = _job(client, base)
    path = job.url+'/permits'
    for values in [{'verified': False}, {'end': '2026-11-01'}, {'start': '2026-02-30'},
                   {'boundary': [['117.12345678', '24'], *INSIDE]}, {'boundary': [['999', '0'], *INSIDE]}]:
        assert client.post(path, json=_register(job, **values)).status_code == 422
    _ok(client.post(path, json=_register(job, boundary=[])))
    patrol, row = _patrol(client, base)
    token = _ok(client.get(patrol))['candidates'][0]['id']
    for wrong, other in [_patrol(client, base, '东侧作业班'), _patrol(client, flows('第二个应用'))]:
        assert _ok(client.get(wrong))['candidates'] == []
        assert client.post(wrong, json=_check(other, token)).status_code == 409
        missing = _ok(client.post(wrong, json=_check(other, None)))
        assert '待补充作业批文' in missing['history'][0]['basis']
    cmp = _ok(client.post(patrol, json=_check(row, token)))['history'][0]
    assert cmp['position'] == '资料不足' and '待补充批准边界' in cmp['basis']
    with TestClient(app) as outsider:
        _, _, foreign = _operator(outsider, account[2])
        assert outsider.get(path, headers={'X-Workspace-ID': foreign}).status_code == 404
        assert outsider.post(patrol, json=_check(row, token, revision=1)).status_code == 404
        assert outsider.post(path, json=_register(job, revision=1, reason='更正')).status_code == 404


def test_concave_permit_rejects_an_edge_that_leaves_and_reenters_through_vertices():
    # An inward rectangular notch. All vertices of the triangle are in bounds,
    # but the top edge of the triangle crosses the open notch between its tips.
    approved = _ring([['0','0'], ['5','0'], ['5','5'], ['4','5'], ['4','2'],
                      ['2','2'], ['2','5'], ['0','5']])
    assert not _covered(approved, _ring([['1','5'], ['5','5'], ['1','1']]))
    assert _covered(approved, _ring([['0','0'], ['5','0'], ['5','2'], ['0','2'], ['0','0']]))
    assert _covered(list(reversed(approved)), approved)
    for bad in [[['0','0'], ['1','1'], ['2','2']],
                [['0','0'], ['3','3'], ['1','3'], ['3','0']],
                [['0','0'], ['0','1'], ['0','0']], [['0','0'], ['1','1']]]:
        with pytest.raises(HTTPException):
            _ring(bad)


def test_selected_dossier_isolates_same_name_and_keeps_evidence_at_archive(client, flows, account):
    from sqlalchemy.orm import Session
    from generic_agents.industry_task_models import IndustryObjectRecord
    from tests.test_forest_ecology import EXAMPLES

    base = flows()
    first, second, unrelated = [_job(client, base) for _ in range(3)]
    for i, j in enumerate([first, second, unrelated]):
        _ok(client.post(j.url+'/permits', json=_register(j, number=f'批准单 {i}')))
    patrol, row = _patrol(client, base)
    options = _ok(client.get(patrol))['candidates']
    wrong, = [v for v in options if v['task_id'] == unrelated.row['id']]
    with Session(engine()) as db, db.begin():
        for task_id in [first.row['id'], second.row['id'], row['id']]:
            db.add(IndustryObjectRecord(workspace_id=account[2], app_id=base.split('/')[-2],
                task_id=task_id, root_id=first.row['id'],
                origin_id=first.row['id'] if task_id != first.row['id'] else None))
    linked = _ok(client.get(patrol))['candidates']
    assert {v['task_id'] for v in linked} == {first.row['id'], second.row['id']}
    assert client.post(patrol, json=_check(row, wrong['id'])).status_code == 409
    saved = _ok(client.post(patrol, json=_check(row, linked[0]['id'], observed='2027-01-02')))
    path = patrol.removesuffix('/permits')
    for i, fields in enumerate(EXAMPLES['patrol']):
        if i:
            row = _post(client, path, row, 'accept')
        if i == 2:
            assert _ok(client.get(patrol))['can_apply']
            fields = dict(fields, basis=saved['history'][0]['basis'])
        revision = {'comparison_revision': saved['revision']} if i == 2 else {}
        row = _post(client, path, row, 'advance', answers=fields, note='现场核实后保留核查依据', **revision)
    engine().dispose()
    assert row['status'] == 'completed' and '已过期' in row['history'][2]['answers']['basis']
    review = _ok(client.get(patrol))
    assert not review['can_write'] and review['history'] == saved['history']
    assert client.post(patrol, json=_check(row, linked[0]['id'], revision=1)).status_code == 403


def test_compare_again_after_draft_before_submission(client, flows):
    from tests.test_forest_ecology import EXAMPLES
    from tests.test_industry_tasks import _command

    base = flows()
    job = _job(client, base)
    _ok(client.post(job.url+'/permits', json=_register(job)))
    patrol, row = _patrol(client, base)
    path = patrol.removesuffix('/permits')
    for fields in EXAMPLES['patrol'][:2]:
        row = _post(client, path, row, 'advance', answers=fields, note='已核查')
        row = _post(client, path, row, 'accept')
    permit = _ok(client.get(patrol))['candidates'][0]['id']
    first = _ok(client.post(patrol, json=_check(row, permit)))['history'][0]
    fields = dict(EXAMPLES['patrol'][2], basis=first['basis'])
    row = _post(client, path, row, 'save', answers=fields, comparison_revision=1, note='现场核对中')
    engine().dispose()
    snapshot = _ok(client.get(path))
    assert snapshot['draft_basis']['comparison_revision'] == 1 and snapshot['answers'] == fields
    _ok(client.post(job.url+'/permits', json=_register(job, revision=1, number='更新后', reason='日期核正')))
    assert client.post(path, json=_command(row, 'advance', comparison_revision=1)).status_code == 409
    newer = _ok(client.get(patrol))['candidates'][0]['id']
    second = _ok(client.post(patrol, json=_check(row, newer, revision=1)))['history'][0]
    for options in ({}, {'comparison_revision': 1}):
        assert client.post(path, json=_command(row, 'advance', **options)).status_code == 409
    assert client.post(path, json=_command(row, 'advance', comparison_revision=2)).status_code == 409
    stale = dict(fields, basis=first['basis']+'现场备注'+second['basis'])
    assert client.post(path, json=_command(row, 'advance', comparison_revision=2, answers=stale)).status_code == 409
    assert _ok(client.get(path))['answers'] == fields
    refreshed = _post(client, path, row, 'advance', comparison_revision=2,
                      answers=dict(fields, basis=second['basis']))
    assert '更新后' in refreshed['history'][-1]['answers']['basis']
