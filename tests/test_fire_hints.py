"""Follow-up evidence that never belonged to a dispatch."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import now
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _check_model, _endpoint, _media, _seed
from tests.test_fire_sampling import _due, _sample
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


def _shoot(wid, patch, serial, kind='weak'):
    _due(wid)
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        if row.data.get('sent'):
            row.data = {**row.data, 'sent': {**row.data['sent'], 'at': (now()-timedelta(seconds=190)).isoformat()}}
    patch.setattr(worker, 'capture', lambda *a: [(now(), _media(serial))])
    patch.setattr(worker, 'infer', lambda *a: [dict(_frame(), alarm=False,
                  category=kind, reason='需要复查')])
    assert worker.watch_once(wid)
    process(wid)


def test_unassigned_lead_can_be_seen_and_corrected_without_creating_an_incident(client, station, monkeypatch):
    wid, url, current, change, _ = station
    path = _endpoint(url, current)
    _shoot(wid, monkeypatch, 13)
    engine().dispose()
    assert current()['pending_hints'] == 1
    data = _ok(client.get(path+'?view=hints'))
    assert data['hints'] == 1 and data['pending'] == data['reviewed'] == data['spot'] == 0
    item, = data['frames']
    assert item['hint'] and 'score' not in item and 'reason' not in item
    image = path+'/hint/'+item['id']
    assert client.get(image).content == _media(13)
    assert current.staff.get(image).status_code == 403
    assert client.get(path+'/'+item['id']).status_code == 404
    label = dict(frame_id=item['id'], label='smoke')
    assert client.post(path, json=dict(action='label', version=data['version'],
        request_id=str(uuid4()), **label)).status_code == 404
    after = _change(client, path, 'hint_label', **label)
    assert after['hints'] == 0 and after['confirmed'] == after['examined'] == 1
    engine().dispose()
    found, = _ok(client.get(path+'?view=confirmed'))['frames']
    assert found['label'] == 'smoke' and found['id'] == item['id']
    assert current()['pending_hints'] == 0
    with Session(engine()) as db:
        assert not db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid))
    assert not _ok(client.get(url+'/tasks'))['items']
    _change(client, path, 'hint_label', frame_id=item['id'], label='uncertain')
    assert not _ok(client.get(path+'?view=confirmed'))['frames']
    _ok(change('stop'))
    assert client.get(image).status_code == 409


def test_learned_false_follow_up_disables_proposal_and_survives_restart(client, station, monkeypatch):
    wid, url, current, _, _ = station
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels = _seed(db, wid)
    path = _endpoint(url, current)
    for pair in labels[:-1]:
        _change(client, path, 'label', **pair)
    chosen = _change(client, path, 'authorize')
    assert _change(client, path, 'publish')['active']
    report = chosen['candidate']
    _shoot(wid, monkeypatch, 15, kind='insufficient')
    item, = _ok(client.get(path+'?view=hints'))['frames']
    _change(client, path, 'hint_label', frame_id=item['id'], label='clear')
    engine().dispose()
    _check_model(wid, None)
    latest = _ok(client.get(path))
    assert not latest['active'] and not latest['candidate']['recommended']
    assert latest['hint_check']['false'] == 1 and latest['blocked_by_hint']
    for k in ('train_positive','train_negative','holdout_positive','holdout_negative'):
        assert latest['candidate'][k] == report[k]
    def publish(version):
        return client.post(path, json=dict(action='publish', request_id=str(uuid4()), version=version))
    assert publish(latest['version']).status_code == 409
    with Session(engine()) as db, db.begin():
        frame = db.get(FireFrame, item['id'])
        saved = dict(frame.data)
        frame.data = {k: v for k, v in saved.items() if k != 'hint'}
    # A missing review must never appear to be a clean evaluation set.
    assert _ok(client.get(path))['blocked_by_hint']
    assert publish(latest['version']).status_code == 409
    _change(client, path, 'revoke')
    restarted = _change(client, path, 'authorize')
    assert restarted['blocked_by_hint'] and publish(restarted['version']).status_code == 409
    with Session(engine()) as db, db.begin():
        db.get(FireFrame, item['id']).data = saved
    _change(client, path, 'hint_label', frame_id=item['id'], label='smoke')
    assert not _ok(client.get(path))['active']
    assert _change(client, path, 'publish')['active']
    with Session(engine()) as db, db.begin():
        frame = db.get(FireFrame, item['id'])
        frame.data = {**frame.data, 'features': {**frame.data['features'], 'secondary_score': .04}}
    assert client.get(path+'/hint/'+item['id']).status_code == 409
    assert _ok(client.get(path))['blocked_by_hint']
    assert not _ok(client.get(path))['active']
    _check_model(wid, None)


def test_independent_sample_never_appears_as_extra_hint(client, station, monkeypatch):
    wid, url, current, _, _ = station
    path = _endpoint(url, current)
    _sample(client, path)
    _shoot(wid, monkeypatch, 12)
    data = _ok(client.get(path))
    assert data['spot'] == 1 and not data['hints'] and not current()['pending_hints']
