"""Exercise original sensor receipts, new evidence and actual decision writes."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.industry_worker import process_app
from generic_agents.models import Audit, Event
from generic_agents.workspace_observation_intake import deliver_pending, reconcile_daily
from tests.test_industry_automation import smoke_app
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _create, _post
from tests.test_setup_trial import _ok


def _incident(client):
    app = smoke_app(client)
    p, api, sensor, _ = _sources(client, app)
    _ok(client.put(api, json=sensor))
    first = _ingest(client, sensor, {'smoke_concentration': 79}, age=18)
    queue = URL + '/' + app['id'] + '/tasks'

    def tick():
        assert process_app(p.workspace_id, app['id'])

    tick()
    row, = _ok(client.get(queue))['items']
    return p, api, sensor, queue + '/' + row['id'], first, tick


def _decision(client, path, tick, *, field='alarm'):
    for _ in ('intake', 'dispatch'):
        accepted = _post(client, path, _ok(client.get(path)), 'accept')
        _post(client, path, accepted, 'advance', note='值班人员已安排核查。')
    tick()
    accepted = _post(client, path, _ok(client.get(path)), 'accept')
    _post(client, path, accepted, 'advance', note='现场核查记录', findings={'field': field})
    tick()
    tick()
    _post(client, path, _ok(client.get(path)), 'accept')
    return _ok(client.get(path))


def test_daily_receipt_verifies_the_same_two_readings_without_new_votes(client):
    p, _, grant, path, first, tick = _incident(client)
    second = _ingest(client, grant, {'smoke_concentration': 13}, mode='manual')
    def read():
        return _ok(client.get(path))['incident_evidence']
    initial = read()
    assert initial['total'] == 2 and initial['conflict']
    assert [i['mode'] for i in initial['items']] == ['人工启动', '自动采集']
    assert [i['triggered'] for i in initial['items']] == [False, True]
    assert not any(i['daily'] for i in initial['items'])
    assert '13' in initial['items'][0]['summary'] and '阈值 50' in initial['items'][0]['summary']
    assert first not in str(initial) and second not in str(initial)
    deliver_pending(p.workspace_id)
    assert reconcile_daily(p.workspace_id) == 1
    deliver_pending(p.workspace_id)
    engine().dispose()
    after = read()
    assert after['token'] == initial['token'] and after['total'] == 2
    assert all(item['received'] and item['daily'] for item in after['items'])
    with Session(engine()) as db, db.begin():
        daily = db.scalar(select(Event).filter_by(workspace_id=p.workspace_id, kind='perception.daily'))
        daily.data = {**daily.data, 'business_day': '1999-07-15'}
    assert not any(i['daily'] for i in read()['items'])


def test_late_supplement_needs_recheck_and_archive_never_borrows_a_new_event(client):
    p, _, grant, path, first_id, tick = _incident(client)
    row = _decision(client, path, tick)
    before = row['incident_evidence']
    assert not before['changed'] and not before['conflict']
    second_id = _ingest(client, grant, {'smoke_concentration': 9}, mode='manual')
    current = _ok(client.get(path))
    after = current['incident_evidence']
    assert after['changed'] and after['conflict'] and '待复核' in current['coordination']['advice']
    for kw in [{}, {'evidence_token': before['token']}]:
        stale = _command(row, 'advance', note='原结论', **kw)
        assert client.post(path, json=stale).status_code == 409
    send = _command(row, 'advance', note='核实了不同时间的结果', evidence_token=after['token'])
    assert _ok(client.post(path, json=send))['status'] == 'completed'
    assert _ok(client.post(path, json=send))['status'] == 'completed'
    engine().dispose()
    with Session(engine()) as db:
        audit, = db.scalars(select(Audit).where(
            Audit.workspace_id == p.workspace_id, Audit.object_id == row['id'],
            Audit.action == 'industry.incident.evidence'))
        assert set(audit.data['pins']) == {first_id, second_id}
    _ingest(client, grant, {'smoke_concentration': 91})
    tick()
    archive = _ok(client.get(path))['incident_evidence']
    assert archive['items'] == after['items'] and archive['token'] == after['token']
    queue = path.rsplit('/', 1)[0]
    new, = [i for i in _ok(client.get(queue))['items'] if i['id'] != row['id']]
    recent = _ok(client.get(queue + '/' + new['id']))['incident_evidence']
    assert recent['total'] == 1 and '91' in recent['items'][0]['summary']


def test_revoked_measurement_is_not_reused_to_sign_an_open_decision(client):
    _, api, sensor, path, _, tick = _incident(client)
    row = _decision(client, path, tick)
    before = row['incident_evidence']
    _ok(client.put(api, json={**sensor, 'bound': False, 'version': 1}))
    engine().dispose()
    current = _ok(client.get(path))['incident_evidence']
    assert current['changed'] and not current['items']
    stale = _command(row, 'advance', note='确认', evidence_token=before['token'])
    assert client.post(path, json=stale).status_code == 409
    revised = _command(row, 'advance', note='仅依现场记录决定', evidence_token=current['token'])
    assert _ok(client.post(path, json=revised))['status'] == 'completed'
    _ok(client.put(api, json={**sensor, 'version': 2}))
    assert not _ok(client.get(path))['incident_evidence']['items']


def test_disagreement_already_known_at_assessment_requires_operator_review(client):
    _, _, _, path, _, tick = _incident(client)
    row = _decision(client, path, tick, field='clear')
    evidence = row['incident_evidence']
    assert evidence['conflict'] and not evidence['changed']
    blind = _command(row, 'advance', note='直接归档')
    assert client.post(path, json=blind).status_code == 409
    reviewed = _command(row, 'advance', note='已核对现场与传感器记录', evidence_token=evidence['token'])
    assert _ok(client.post(path, json=reviewed))['status'] == 'completed'


def test_new_manual_report_after_field_clear_requires_a_fresh_decision(client):
    _, _, _, path, _, tick = _incident(client)
    first = _decision(client, path, tick, field='clear')
    original = first['incident_evidence']
    queue = path.rsplit('/', 1)[0]
    body = _create(first['business_key'], subject=first['subject'], title='山腰又见烟带',
                   description='东侧山腰新增烟点，请另行核查。')
    second = _ok(client.post(queue, json=body))
    assert second['id'] != first['id'] and second['alert']['stage'] == 'intake'
    engine().dispose()
    current = _ok(client.get(path))
    evidence = current['incident_evidence']
    assert evidence['changed'] and '同一地点再次报警' in evidence['message']
    assert evidence['token'] != original['token'] and evidence['items'] == original['items']
    assert current['alert']['reports'] == first['alert']['reports']
    assert '待复核' in current['coordination']['advice']
    stale = _command(first, 'advance', note='已排除', evidence_token=original['token'])
    assert client.post(path, json=stale).status_code == 409
    # A replay is not a second report and cannot invalidate the fresh review.
    assert _ok(client.post(queue, json=body))['id'] == second['id']
    checked = _command(first, 'advance', note='本次已核对，另案跟进', evidence_token=evidence['token'])
    assert _ok(client.post(path, json=checked))['status'] == 'completed'
    assert _ok(client.get(queue + '/' + second['id']))['status'] == 'pending'
