"""Alarm-relative plume marks on controlled images, including pre-location records."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_onset as onset, industry_video_worker as worker
from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.models import Audit, now
from tests.test_fire_alarm_window import _book, _replay, _start
from tests.test_fire_alert_display import _first
from tests.test_fire_review import _change
from tests.test_industry_video import process, station  # noqa: F401
from tests.test_setup_trial import _ok

LEFT = [.05, .18, .22, .32]
RIGHT = [.65, .25, .78, .49]


@pytest.fixture
def window(client, station, monkeypatch):  # noqa: F811
    wid, url, current = _start(client, station)
    _replay(monkeypatch)
    assert worker.watch_once(wid)
    process(wid)
    task = _first(client, url)['task_id']
    path, frame, root = _book(client, url, current, task)
    return wid, path, frame, root, task


def _request(state, index, label, **extra):
    return dict(version=state['version'], request_id=str(uuid4()), index=index, label=label, **extra)


def _save(client, root, state, index, label, **extra):
    updated = _ok(client.post(root, json=_request(state, index, label, **extra)))
    assert updated['version'] == state['version'] + 1
    assert updated['frames'][index]['label'] == label
    return updated


def _record(db, wid):
    return db.scalars(select(onset.FireWindow).filter_by(workspace_id=wid)).one()


def _context(state, index, *items):
    return dict(version=state['version'], request_id=str(uuid4()), index=index, context=list(items))


def test_context_survives_reload_retry_and_primary_corrections_without_changing_training(
        client, window, station):  # noqa: F811
    wid, _, frame, root, _ = window
    with Session(engine()) as db:
        anchor = db.get(FireFrame, frame)
        before = (anchor.version, anchor.label, anchor.data)
    state = _save(client, root, _ok(client.get(root)), 0, 'clear')
    state = _save(client, root, state, 2, 'smoke', region=RIGHT)
    marks = [dict(kind='landmark', region=LEFT), dict(kind='cloud', region=[.4,.2,.5,.3]),
             dict(kind='plume', region=[.4,.5,.55,.7]), dict(kind='cloud', region=[.72,.7,.85,.8])]
    request = _context(state, 2, *marks)
    assert station[2].staff.post(root, json=request).status_code == 403
    saved = _ok(client.post(root, json=request))
    assert saved['version'] == state['version']+1
    assert saved['frames'][2] == dict(state['frames'][2], context=marks)
    assert saved['frames'][:2] == state['frames'][:2]
    assert _ok(client.post(root, json=request)) == saved
    assert client.post(root, json=dict(request, context=[])).status_code == 409
    assert client.post(root, json=_context(state, 2)).status_code == 409
    assert client.post(root, json=_request(state, 2, None)).status_code == 409
    other = _ok(client.post(root, json=_context(saved, 1, marks[2])))
    assert other['smoke_at'] == state['smoke_at'] and other['clear_at'] == state['clear_at']
    assert other['frames'][1]['label'] is None
    engine().dispose()
    assert _ok(client.get(root)) == _ok(client.post(root, json=request)) == other
    revised = _save(client, root, other, 2, 'smoke', region=LEFT)
    assert revised['frames'][2]['context_conflict'] and revised['frames'][2]['context_needs_review']
    assert revised['frames'][2]['context'] == marks and revised['frames'][2]['region'] == LEFT
    assert client.post(root, json=_context(revised, 2, *marks)).status_code == 422
    corrected = _ok(client.post(root, json=_context(revised, 2, *marks[1:])))
    assert 'context_needs_review' not in corrected['frames'][2]
    assert corrected['frames'][2]['context'] == marks[1:]
    removed = _ok(client.post(root, json=_context(corrected, 2)))
    assert removed['frames'][2] == dict(state['frames'][2], region=LEFT)
    assert removed['frames'][1] == other['frames'][1]
    assert _ok(client.post(root, json=_context(removed, 2))) == removed
    assert _ok(client.post(root, json=request)) == removed
    with Session(engine()) as db:
        anchor = db.get(FireFrame, frame)
        assert (anchor.version, anchor.label, anchor.data) == before
        record = _record(db, wid)
        receipt = db.scalars(select(Audit).filter_by(workspace_id=wid, action=onset.EVENT,
                                                    object_id=record.data['review_receipt'])).one()
        assert receipt.data['sha'] == record.data['info']['frames'][2]['sha']
        assert receipt.data['context'] is None and receipt.data['previous_context']['items'] == marks[1:]
    _ok(station[3]('stop'))
    assert client.post(root, json=request).status_code == 409
    assert client.get(root + '/history').status_code == 409


def test_context_rejects_invalid_or_ambiguous_places_and_mixed_requests(client, window):
    _, _, _, root, _ = window
    state = _ok(client.get(root))
    item = dict(kind='landmark', region=[0,0,.5,.5])
    valid = _context(state, 1, item)
    for changes in (dict(context=None), dict(label=None), dict(region=None), dict(label='other',region=LEFT),
                    dict(index=True), dict(context=[item]*5), dict(context=[dict(item, kind='smoke')]),
                    dict(context=[dict(item, extra=True)]), dict(context=[dict(kind='cloud')])):
        assert client.post(root, json=dict(valid, **changes)).status_code == 422
    assert client.post(root, json={k:v for k,v in valid.items() if k!='context'}).status_code == 422
    for invalid in (None, [], [.3, .4, .2, .5], [-.1, 0, .5, .5], [0, 0, .1, 1.1],
                    [False, 0, .1, .5], [0, 0, '0.4', .7]):
        assert client.post(root, json=_context(state, 1, dict(item, region=invalid))).status_code == 422
    for region in (item['region'], [0,0,.25,.5]):
        assert client.post(root, json=_context(state, 1, item, dict(kind='plume',region=region))).status_code == 422
    assert _ok(client.get(root)) == state
    state = _save(client, root, state, 1, 'smoke', region=[0,0,.25,.5])
    assert client.post(root, json=_context(state, 1, item)).status_code == 422
    saved = _ok(client.post(root, json=_context(state, 1, dict(item, region=[.25,0,.5,.5]))))
    assert saved['frames'][1]['label'] == 'smoke' and saved['frames'][1]['context']


def test_context_needs_its_own_reconfirmation_after_target_change_and_expires(client, window):
    wid, path, frame, root, _ = window
    state = _save(client, root, _ok(client.get(root)), 1, 'smoke', region=LEFT)
    item = dict(kind='cloud', region=RIGHT)
    req = _context(state, 1, item)
    _ok(client.post(root, json=req))
    _change(client, path, 'label', frame_id=frame, label='smoke', region=LEFT)
    moved = _ok(client.post(root, json=req))
    assert moved['frames'][1]['needs_review'] and moved['frames'][1]['context_needs_review']
    regular = _save(client, root, moved, 1, 'smoke', region=LEFT)
    assert regular['frames'][1]['context_needs_review']
    assert 'context_conflict' not in regular['frames'][1]
    request = _context(regular, 1, item)
    updated = _ok(client.post(root, json=request))
    assert updated['frames'][1]['context'] == [item] and 'context_needs_review' not in updated['frames'][1]
    assert updated['smoke_at'] == regular['smoke_at']
    with Session(engine()) as db, db.begin():
        _record(db, wid).expires_at = now() - timedelta(seconds=1)
    assert client.post(root, json=request).status_code == 404
    assert client.get(root + '/1').status_code == 404
    assert _ok(client.get(root + '/history')) == dict(updated, archived=True)


def test_context_cannot_be_injected_removed_or_replayed_from_an_older_receipt(client, window):
    wid, _, _, root, _ = window
    state = _ok(client.get(root))
    with Session(engine()) as db, db.begin():
        record = _record(db, wid)
        original = record.data
        record.data = dict(original, contexts={})
    assert client.get(root).status_code == 409
    with Session(engine()) as db, db.begin():
        _record(db, wid).data = original
    state = _ok(client.post(root, json=_context(state, 0, dict(kind='cloud', region=LEFT))))
    with Session(engine()) as db:
        older = _record(db, wid).data
    request = _context(state, 0, dict(kind='landmark', region=RIGHT))
    _ok(client.post(root, json=request))
    with Session(engine()) as db:
        valid = _record(db, wid).data
    for snapshot in (dict(valid, contexts=older['contexts']),
                     {k:v for k,v in valid.items() if k!='contexts'}, older):
        with Session(engine()) as db, db.begin():
            record = _record(db, wid)
            record.data = snapshot
            if snapshot is older:
                record.version -= 1
        assert client.get(root).status_code == 409
        assert client.get(root+'/0').status_code == 409
        assert client.post(root, json=request).status_code == 409


def test_edit_remove_and_retract_box_with_retry_and_revocation(client, window, station):  # noqa: F811
    wid, _, _, root, _ = window
    state = _ok(client.get(root))
    state = _save(client, root, state, 1, 'smoke')
    request = _request(state, 1, 'smoke', region=LEFT)
    assert station[2].staff.post(root, json=request).status_code == 403
    tagged = _ok(client.post(root, json=request))
    assert tagged['frames'][1]['region'] == LEFT
    assert _ok(client.post(root, json=request)) == tagged
    assert client.post(root, json=dict(request, region=RIGHT)).status_code == 409
    assert client.post(root, json=_request(state, 1, 'smoke', region=RIGHT)).status_code == 409
    moved = _save(client, root, tagged, 1, 'smoke', region=RIGHT)
    assert moved['frames'][1]['region'] == RIGHT
    assert _ok(client.post(root, json=request)) == moved
    engine().dispose()
    assert _ok(client.get(root)) == moved
    unboxed = _save(client, root, moved, 1, 'smoke')
    assert unboxed['frames'][1].get('region') is None
    assert unboxed['smoke_at'] == state['frames'][1]['at']
    boxed = _save(client, root, unboxed, 1, 'smoke', region=LEFT)
    undone = _save(client, root, boxed, 1, None)
    assert undone['smoke_at'] == undone['alarm_at']
    assert undone['frames'][1].get('region') is None
    with Session(engine()) as db:
        record = _record(db, wid)
        assert record.data['locations'] == record.data['marks'] == {}
        receipt = db.scalars(select(Audit).filter_by(workspace_id=wid, action=onset.EVENT,
                                                     object_id=record.data['review_receipt'])).one()
        assert receipt.data['sha'] == record.data['info']['frames'][1]['sha']
        assert receipt.data['previous_location']['region'] == LEFT
    _ok(station[3]('stop'))
    assert client.get(root).status_code == 409
    assert client.post(root, json=request).status_code == 409


def test_other_plume_is_neither_onset_nor_clear(client, window):
    _, _, _, root, _ = window
    state = _ok(client.get(root))
    for label in ('clear', 'uncertain', None):
        assert client.post(root, json=_request(state, 1, label, region=LEFT)).status_code == 422
    for fields in ({}, {'region': None}, {'region': [0, 0, 0, 1]}, {'region': [0, 0, 1.1, 1]}):
        assert client.post(root, json=_request(state, 1, 'other', **fields)).status_code == 422
    assert _ok(client.get(root)) == state
    state = _save(client, root, state, 0, 'clear')
    state = _save(client, root, state, 2, 'smoke', region=RIGHT)
    state = _save(client, root, state, 1, 'smoke', region=LEFT)
    assert state['smoke_at'] == state['frames'][1]['at']
    state = _save(client, root, state, 1, 'other', region=LEFT)
    assert state['frames'][1]['region'] == LEFT
    assert state['smoke_at'] == state['frames'][2]['at']
    assert state['clear_at'] == state['frames'][0]['at']
    state = _save(client, root, state, 2, 'uncertain')
    assert state['frames'][2].get('region') is None
    assert state['smoke_at'] == state['alarm_at']
    assert _ok(client.get(root)) == state


def test_alarm_relocalized_preserves_prior_boxes_until_reconfirmed(client, window):
    _, path, frame, root, _ = window
    _change(client, path, 'label', frame_id=frame, label='smoke', region=LEFT)
    state = _ok(client.get(root))
    assert state['alarm_region'] == LEFT
    state = _save(client, root, state, 0, 'clear')
    state = _save(client, root, state, 1, 'smoke', region=LEFT)
    state = _save(client, root, state, 2, 'other', region=RIGHT)
    _change(client, path, 'label', frame_id=frame, label='smoke', region=RIGHT)
    moved = _ok(client.get(root))
    assert moved['alarm_region'] == RIGHT
    assert moved['smoke_at'] == moved['alarm_at']
    assert moved['clear_at'] == state['frames'][0]['at']
    for index, label, region in ((1, 'smoke', LEFT), (2, 'other', RIGHT)):
        row = moved['frames'][index]
        assert row['label'] is None and row['needs_review']
        assert row['previous_label'] == label and row['region'] == region
    assert client.post(root, json=_request(state, 2, 'smoke', region=RIGHT)).status_code == 409
    moved = _save(client, root, moved, 1, 'other', region=LEFT)
    moved = _save(client, root, moved, 2, 'smoke', region=RIGHT)
    assert moved['smoke_at'] == moved['frames'][2]['at']
    assert not any(row.get('needs_review') for row in moved['frames'])
    assert _ok(client.get(root)) == moved


def test_pre_location_receipt_retries_but_cannot_confirm_a_new_target(client, window):
    wid, path, frame, root, task = window
    state = _ok(client.get(root))
    request = _request(state, 1, 'smoke')
    # Store the exact pre-region signature and label-only snapshot, without using the new writer.
    with Session(engine()) as db, db.begin():
        record = _record(db, wid)
        anchor = db.get(FireFrame, frame)
        actor = anchor.data['reviewer']
        record.version += 1
        record.data = dict(record.data, marks={'1': 'smoke'})
        db.add(Audit(workspace_id=wid, action=onset.EVENT, actor_id=actor,
                     object_id=request['request_id'], data=dict(
                         signature=digest([record.id, frame, actor, request]), frame=frame, task=task,
                         position=1, sha=record.data['info']['frames'][1]['sha'], previous=None,
                         label='smoke', version=record.version, anchor_version=anchor.version)))
    old = _ok(client.get(root))
    assert old['smoke_at'] == old['frames'][1]['at']
    assert _ok(client.post(root, json=request)) == old
    assert client.post(root, json=dict(request, region=LEFT)).status_code == 409
    _change(client, path, 'label', frame_id=frame, label='smoke', region=LEFT)
    moved = _ok(client.post(root, json=request))
    row = moved['frames'][1]
    assert row['label'] is None and row['needs_review'] and row['previous_label'] == 'smoke'
    assert row.get('region') is None and moved['smoke_at'] == moved['alarm_at']
    restored = _save(client, root, moved, 1, 'smoke', region=LEFT)
    assert restored['smoke_at'] == row['at']
    assert _ok(client.get(root)) == restored


def test_missing_forged_and_rolled_back_location_metadata_block_access(client, window):
    wid, _, _, root, _ = window
    state = _save(client, root, _ok(client.get(root)), 1, 'smoke', region=LEFT)
    with Session(engine()) as db:
        older = _record(db, wid).data
    state = _save(client, root, state, 1, 'smoke', region=RIGHT)
    with Session(engine()) as db:
        valid = _record(db, wid).data
    stripped = {k: v for k, v in valid.items() if k not in ('locations', 'review_receipt')}
    altered = dict(valid, locations={'1': dict(valid['locations']['1'], region=LEFT)})
    for snapshot in (stripped, altered, older):
        with Session(engine()) as db, db.begin():
            record = _record(db, wid)
            record.data = snapshot
            if snapshot is older:
                record.version -= 1
        assert client.get(root).status_code == 409
        assert client.get(root + '/1').status_code == 409
        assert client.post(root, json=_request(state, 1, None)).status_code == 409
