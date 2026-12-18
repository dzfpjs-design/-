"""Camera event independence and failure recovery using the isolated review database."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_review_partition as split
from generic_agents.db import engine
from generic_agents.fire_camera_pairs import _ACTION
from generic_agents.fire_learning import train
from generic_agents.fire_review import FireBook, FireFrame, _learn
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Observation, now
from generic_agents.security import Principal
from generic_agents.services import audit
from tests.test_fire_learning import _data, _frame
from tests.test_fire_review import _change, _check_model, _endpoint, _seed
from tests.test_industry_video import process, station, worker


def test_local_observation_day_and_original_clock_are_required():
    stamp = datetime(2026, 6, 30, 15, 59, 59, tzinfo=timezone.utc)
    assert split.capture_day(stamp, stamp.astimezone(split.LOCAL)) == '2026-06-30'
    later = stamp + timedelta(seconds=1)
    assert split.capture_day(later, later) == '2026-07-01'
    for broken in (None, stamp.replace(tzinfo=None), later):
        with pytest.raises(ValueError, match='观测时间'):
            split.capture_day(stamp, broken)
        with pytest.raises(ValueError, match='观测时间'):
            split.capture_day(broken, stamp)


def test_fixed_day_roles_and_transitive_cases_do_not_leak():
    days = {split.role('cam', f'2026-05-{d:02}'): f'2026-05-{d:02}' for d in range(1, 32)}
    day, other = days['train'], days['holdout']
    yes, no = {'positive': True}, {'positive': False}
    records = [('b', day, yes), ('c', day, yes), ('d', other, no)]
    base = split.examples('cam', records, [])
    assert [x['split'] for x in base] == ['train', 'train', 'holdout']
    assert [x['group'] for x in base] == ['b', 'c', 'd']
    assert split.examples('cam', records, [('a', 'b')]) == base
    links = [('c', 'a'), ('a', 'b')]
    merged = split.examples('cam', records, links)
    assert [x['group'] for x in merged] == ['b', 'b', 'd']
    for extra in [('c', other, yes), ('b', day, no)]:
        assert split.examples('cam', records+[extra], links) == base[2:]
    assert split.examples('cam', records, links+[('a', 'd')]) == []


def test_discarded_cases_can_veto_but_never_score_a_hit():
    controls = _data()
    model = train(controls)['model']
    mixed = [('one', '2026-05-01', _frame(8)),
             ('one', '2026-05-01', _frame(9, positive=False))]
    assert not split.examples('cam', mixed, [])
    assert '排除烟雾' in split.objection(model, [row for _, _, row in mixed])
    assert '位置' in split.objection(model, [_frame(10, region=[.7, .8, .8, .9])])
    assert not split.objection(model, controls)


def test_undo_and_release_boundaries(client, station):
    wid, _, _, _, _ = station
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        grant = db.get(IndustryObservationGrant, row.grant_id)
        p = Principal(row.actor_id, wid, 'admin', '')
        a, b, c = [str(uuid4()) for _ in range(3)]
        def log(older, newer, decision, revision, **details):
            data = dict(previous=older, release=grant.release_id, app=grant.app_id,
                        decision=decision, revision=revision)
            audit(db, p, _ACTION, newer, {**data, **details})
            db.flush()
        log(a, b, 'same', 1)
        log(b, c, 'same', 1)
        log(a, b, 'different', 2, release=str(uuid4()))
        log(b, c, 'undo', 2, app=str(uuid4()))
        assert split.links(db, wid, grant) == sorted([(a, b), (b, c)])
        assert not split.links(db, str(uuid4()), grant)
        log(a, b, 'undo', 2)
        assert split.links(db, wid, grant) == [(b, c)]
        log(a, b, 'different', 3)
        log(b, c, 'undo', 2)
        assert not split.links(db, wid, grant)


def test_late_batches_drift_new_evidence_and_rollback(client, station):
    wid, url, current, _, _ = station
    path = _endpoint(url, current)
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels = _seed(db, wid)
        queued = now()
        for item in labels:
            frame = db.get(FireFrame, item['frame_id'])
            db.get(IndustryTask, frame.task_id).created_at = queued
    for item in labels[:-1]:
        _change(client, path, 'label', **item)
    result = _change(client, path, 'authorize')
    assert result['candidate']['recommended']
    for role in ('train', 'holdout'):
        for truth in ('positive', 'negative'):
            assert result['candidate'][role+'_'+truth] == 2
    fid = labels[0]['frame_id']
    with Session(engine()) as db, db.begin():
        db.get(FireFrame, fid).observed += timedelta(seconds=1)
    assert client.post(path, json=dict(action='publish', version=result['version'],
                                       request_id=str(uuid4()))).status_code == 409
    _check_model(wid, None)
    with Session(engine()) as db, db.begin():
        frame = db.get(FireFrame, fid)
        frame.observed = db.get(Observation, frame.signal).observed_at
    assert _change(client, path, 'publish')['active']
    engine().dispose()
    _check_model(wid, result['version'])
    # The ninth frame has positive-looking scores. First review rules smoke out.
    after = _change(client, path, 'label', frame_id=labels[-1]['frame_id'], label='clear')
    assert not after['active'] and not after['previous']
    assert not (after['candidate'] or {}).get('recommended')
    engine().dispose()
    _check_model(wid, None)
    with Session(engine()) as db:
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        grant = db.get(IndustryObservationGrant, row.grant_id)
        p = Principal(row.actor_id, wid, 'admin', '')
        replay, reason = _learn(db, p, grant, row, result['version'], verify=True)
        assert not replay['recommended'] and '排除烟雾' in reason
        assert replay['report']['train_negative'] == 2
        book = db.scalar(select(FireBook).filter_by(workspace_id=wid))
        assert not book.data.get('active')
