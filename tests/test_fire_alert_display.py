"""A visible title has a first receipt of its own, independent of dispatch and signing."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_alert_display as display
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Audit, Membership, now
from tests.test_fire_continuity import stream
from tests.test_industry_tasks import _post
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
