"""A visible title has a first receipt of its own, independent of dispatch and signing."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_alert_display as display
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Audit, Membership, now
from tests.test_fire_continuity import stream
from tests.test_industry_handover import _role
from tests.test_industry_tasks import _operator, _post
from tests.test_industry_video import process, station, worker
from tests.test_setup_trial import _ok


def _first(client, url):
    feed = _ok(client.get(url + '/alerts'))
    item, = feed['items']
    assert feed['recent'] == item
    return dict(task_id=item['id'], display_token=item['display_token'])


def test_coincident_alarms_advance_only_after_a_signed_title_receipt(client,station,stream):
    _,observe = stream
    endpoint = station[1]+'/alerts'
    for i in range(3):
        assert observe(190*i,box=(.67,.2,.82,.38) if i==1 else (.1,.2,.3,.4))
    def pending():
        feed = _ok(client.get(endpoint))
        assert len(feed['items'])==feed['total']==3
        return feed
    feed = pending()
    original = [v['id'] for v in feed['items']]
    first = feed['also_pending']
    assert first['id'] != feed['recent']['id']
    assert pending()['also_pending']['id']==first['id']
    for _ in range(2):
        extra = feed['also_pending']
        _ok(client.post(endpoint+'/shown',json=dict(task_id=extra['id'],display_token=extra['display_token'])))
        engine().dispose()
        feed = pending()
        assert [v['id'] for v in feed['items']]==original
        assert feed.get('also_pending',{}).get('id')!=extra['id']
    assert 'also_pending' not in feed
    assert 'display_token' in feed['recent']


def test_camera_display_is_atomic_and_never_accepts(client, station):
    wid, url, current, _, _ = station
    assert worker.watch_once(wid)
    signal = current()['frame']['signal']
    process(wid)
    body = _first(client, url)
    task = body['task_id']
    endpoint = url + '/alerts/shown'
    raw = _ok(client.get(url + '/tasks/' + task))
    assert raw['alert']['stage'] == 'intake' and raw['alert']['waiting']
    with Session(engine()) as db:
        assert display.shown_at(db, wid, task, signal) is None
    before = now()
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = [pool.submit(client.post, endpoint, json=body) for _ in range(4)]
        assert all(_ok(f.result()) == {'ok': True} for f in replies)
    engine().dispose()
    assert 'display_token' not in _ok(client.get(url + '/alerts'))['recent']
    with Session(engine()) as db:
        at = display.shown_at(db, wid, task, signal)
        assert before <= at <= now()
        assert display.shown_at(db, wid, task, str(uuid4())) is None
        assert display.shown_at(db, str(uuid4()), task, signal) is None
        receipt, = db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.alert.shown'))
        assert receipt.created_at == at and receipt.object_id == task and receipt.data['signal_id'] == signal
        assert receipt.actor_id == _ok(client.get('/api/me'))['user_id']
        assert db.get(Audit, receipt.data['opening_id']).action == 'industry.alert.created'
        row = db.get(IndustryTask, task)
        assert row.status == 'pending' and not row.accepted_at and row.version == raw['version']
    duty = client if raw['can_handle'] else current.staff
    _post(duty, url + '/tasks/' + task, raw, 'accept')
    assert client.post(endpoint, json=body).status_code == 409
    with Session(engine()) as db:
        assert display.shown_at(db, wid, task, signal) == at < db.get(IndustryTask, task).accepted_at


def test_display_rejects_wrong_scope_tampering_and_old_polls(client, station, account, monkeypatch):
    wid, url, current, _, _ = station
    assert worker.watch_once(wid)
    signal = current()['frame']['signal']
    process(wid)
    endpoint = url + '/alerts/shown'
    body = _first(client, url)
    task = body['task_id']
    token = body['display_token']
    forged = token[:-1] + ('1' if token[-1] == '0' else '0')
    assert client.post('/api/industry-apps/unknown/alerts/shown', json=body).status_code == 422
    assert client.post(endpoint, json={**body, 'display_token':token[:-1]}).status_code == 422
    assert client.post(endpoint, json={**body, 'display_token':forged}).status_code == 409
    assert client.post(endpoint, json={**body, 'shown_at':now().isoformat()}).status_code == 422
    assert client.post(endpoint, json={**body, 'signal_id':signal}).status_code == 422
    assert client.post(endpoint, json={**body, 'task_id':str(uuid4())}).status_code == 404
    assert current.staff.post(endpoint, json=body).status_code in (403,409)
    actor = _ok(current.staff.get('/api/me'))['user_id']
    with Session(engine()) as db:
        other = db.scalar(select(Membership.workspace_id).filter_by(user_id=actor).where(Membership.workspace_id != wid))
    assert current.staff.post(endpoint, json=body, headers={'X-Workspace-ID':other}).status_code == 404
    with TestClient(app) as tab:
        login = _ok(tab.post('/api/login', json=dict(username=account[0],password=account[1])))
        tab.headers.update({'X-CSRF-Token':login['csrf_token'], 'X-Workspace-ID':wid})
        assert tab.post(endpoint, json=body).status_code == 409
    with monkeypatch.context() as patch:
        patch.setattr(display, 'now', lambda: now()+timedelta(seconds=display._TTL))
        assert client.post(endpoint, json=body).status_code == 409
    with Session(engine()) as db, db.begin():
        assert display.shown_at(db, wid, task, signal) is None
        db.get(IndustryTask, task).version += 1
    assert client.post(endpoint, json=body).status_code == 409
    assert _ok(client.post(endpoint, json=_first(client, url))) == {'ok':True}


def test_later_camera_frame_cannot_claim_the_opening_display(client, station, stream):
    wid, observe = stream
    url = station[1]
    original = observe(0)
    later = observe(190)
    body = _first(client, url)
    task = body['task_id']
    _ok(client.post(url + '/alerts/shown', json=body))
    with Session(engine()) as db:
        linked, = db.scalars(select(Audit).filter_by(workspace_id=wid, object_id=task, action='industry.alert.linked'))
        assert linked.data['signal_id'] == later
        assert display.shown_at(db, wid, task, original)
        assert display.shown_at(db, wid, task, later) is None
    # A damaged legacy row for another frame or another opening must neither
    # populate this timeline nor prevent the real duty page from reporting.
    staff = station[2].staff
    actor = _ok(staff.get('/api/me'))['user_id']
    with Session(engine()) as db, db.begin():
        receipt = display.display_receipt(db, wid, task, original)
        for wrong in ({'signal_id': later}, {'opening_id': linked.id}, {'release_id': str(uuid4())}):
            db.add(Audit(workspace_id=wid, actor_id=actor, action=receipt.action, object_id=task,
                         data=dict(receipt.data, viewer='assigned', **wrong)))
    path = url + '/tasks/' + task
    assert not any(i['label'] == '值班页面首次显示' for i in _ok(staff.get(path))['alert']['timeline'])
    _ok(staff.post(url + '/alerts/shown', json=_first(staff, url)))
    assert sum(i['label'] == '值班页面首次显示' for i in _ok(staff.get(path))['alert']['timeline']) == 1


@pytest.mark.parametrize('admin_first', [True, False])
def test_assigned_and_admin_displays_are_independent(client, station, admin_first):
    wid, url, current, _, _ = station
    assert worker.watch_once(wid)
    signal = current()['frame']['signal']
    process(wid)
    staff = current.staff
    first, second = (client, staff) if admin_first else (staff, client)
    one, two = _first(first, url), _first(second, url)
    task = one['task_id']
    path, endpoint = url + '/tasks/' + task, url + '/alerts/shown'
    assert two['task_id'] == task and one != two
    assert not _ok(client.get(path))['can_handle'] and _ok(staff.get(path))['can_handle']
    assert second.post(endpoint, json=one).status_code == 409
    assert first.post(endpoint, json=two).status_code == 409
    labels = {'assigned': '值班页面首次显示', 'admin': '管理页面首次显示'}
    viewers = ['admin', 'assigned'] if admin_first else ['assigned', 'admin']
    for index, (actor, body) in enumerate(((first, one), (second, two)), 1):
        if index == 2:
            assert _first(actor, url)['task_id'] == task
        for _ in range(2):
            assert _ok(actor.post(endpoint, json=body)) == {'ok': True}
        assert 'display_token' not in _ok(actor.get(url + '/alerts'))['recent']
        alert = _ok(actor.get(path))['alert']
        assert alert['waiting'] and not alert['received_at']
        assert [item['label'] for item in alert['timeline']] == [
            '警报登记', *(labels[v] for v in viewers[:index])]
    engine().dispose()
    raw = _ok(staff.get(path))
    timeline = raw['alert']['timeline']
    listed = next(item for item in _ok(client.get(url + '/tasks'))['items'] if item['id'] == task)
    assert listed['alert']['timeline'] == timeline
    assert timeline[0]['at'] == raw['alert']['reported_at']
    with Session(engine()) as db:
        receipts = db.scalars(select(Audit).filter_by(workspace_id=wid, object_id=task,
            action='industry.alert.shown').order_by(Audit.created_at)).all()
        assert [r.data['viewer'] for r in receipts] == viewers
        assert [r.actor_id for r in receipts] == [_ok(a.get('/api/me'))['user_id'] for a in (first, second)]
        assert [r.created_at for r in receipts] == [datetime.fromisoformat(i['at']) for i in timeline[1:]]
        assert display.display_receipt(db, wid, task, signal).id == receipts[0].id
    signed = _post(staff, path, raw, 'accept')['alert']
    assert signed['received_at'] and signed['timeline'][:-1] == timeline
    assert signed['timeline'][-1]['label'] == '接警签收'
    assert first.post(endpoint, json=one).status_code == second.post(endpoint, json=two).status_code == 409


def test_pending_transfer_cannot_create_an_opening_display(client, station):
    wid, url, current, change, _ = station
    assert worker.watch_once(wid)
    process(wid)
    body = _first(client, url)
    task = body['task_id']
    original = _ok(current.staff.get('/api/me'))['user_id']
    _ok(change('stop'))
    grants = url + '/observation-grants'
    options = _ok(client.get(grants))
    for source in options['grants']:
        fields = ('entity_id', 'source_id', 'extractor_id', 'source', 'metric', 'threshold', 'version', 'max_age_seconds')
        binding = {key: source[key] for key in fields}
        _ok(client.put(grants, json=dict(binding, bound=False, release_id=options['release_id'])))
    handovers = url + '/handovers'
    with TestClient(app) as replacement:
        target, _, _ = _operator(replacement, wid)
        _role(wid, original, 'viewer')
        duty, = (d for d in _ok(client.get(handovers))['duties'] if d['open'])
        _ok(client.post(handovers, json=dict(to=target, request_id=str(uuid4()), role=duty['role'],
                                             token=duty['token'], reason='调整值守分工')))
        assert client.post(url + '/alerts/shown', json=body).status_code == 409
        for actor in (client, replacement):
            item = _ok(actor.get(url + '/alerts'))['recent']
            assert item['id'] == task and 'display_token' not in item
        with Session(engine()) as db:
            assert db.get(IndustryTask, task).status == 'pending'
            assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid, object_id=task,
                action='industry.alert.shown'))
