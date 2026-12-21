"""Camera event independence and failure recovery using the isolated review database."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_review_partition as split
from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.fire_camera_pairs import _ACTION
from generic_agents.fire_learning import train
from generic_agents.fire_review import FireBook, FireFrame, _learn
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Audit, Observation, now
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


def test_newly_linked_evidence_only_vetoes_old_scores_and_never_renames_them():
    days = {split.role('cam', f'2026-05-{d:02}'): f'2026-05-{d:02}' for d in range(1,32)}
    day,other = days['train'],days['holdout']
    smoke = {'positive': True, 'secondary_score': .8}
    original = [(3,'old',('z',day,smoke))]
    links = [('a','bridge'),('bridge','z')]
    before = split.snapshot('cam',original,[],3)
    for task,label,stamp in [('a',True,day),('another',False,other)]:
        extra = (5,'new',(task,stamp,dict(smoke,positive=label)))
        assert split.snapshot('cam',original+[extra],links,3)==before
        assert len(split.snapshot('cam',original+[extra],links,5)[0])==2
    for label,stamp in [(False,day),(True,other)]:
        extra = (5,'new',('a',stamp,dict(smoke,positive=label)))
        rows,proof = split.snapshot('cam',original+[extra],links,3)
        assert not rows and proof!=before[1]
    duplicate = dict(smoke,frame_sha256='a'*64)
    values = [(3,'initial',('one',day,duplicate)),(5,'later',('two',other,duplicate))]
    assert not split.snapshot('cam',values,[],3)[0]
    assert not split.snapshot('cam',values,[],5)[0]


def test_previous_policy_is_not_eligible_for_activation_or_rollback():
    old = dict(revision=2,partition='observed-shanghai-linked-origin-v2')
    saved = dict(authorized_by='admin',active=old,candidate=old,history=[old],spot_basis='proof')
    value = split.usable(saved)
    assert value['needs_evaluation'] and value['authorized_by']=='admin' and value['spot_basis']=='proof'
    assert not value.get('candidate') and not value.get('active') and not value['history']
    assert saved['active']==old and not split.current(old)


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


@pytest.mark.parametrize('case', ['conflict','cross_day','consistent'])
@pytest.mark.parametrize('degraded', [False, True], ids=['both-models','primary-only'])
def test_late_first_label_rechecks_the_active_incident_and_rollback(client, station, case, degraded):
    wid, url, current, _, _ = station
    path = _endpoint(url,current)
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels = _seed(db,wid)
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        def role(f):
            return split.role(row.channel_id,f.observed.astimezone(split.LOCAL).date().isoformat())
        last = db.get(FireFrame,labels[-1]['frame_id'])
        assert role(last)=='train' and labels[-1]['label']=='smoke'
        target = next(f for item in labels[:-1]
                      if item['label']==('clear' if case=='conflict' else 'smoke')
                      and role(f:=db.get(FireFrame,item['frame_id']))==(
                          'holdout' if case=='cross_day' else 'train'))
        # A previously unlabelled supplement to the same archived incident.
        last.task_id = target.task_id
        if degraded:
            # Isolate missing auxiliary scores while retaining the original observation.
            features = dict(last.data['features'], secondary_score=None, secondary_box=None)
            last.data = dict(last.data, features=features)
            source = db.scalar(select(Audit).filter_by(workspace_id=wid, object_id=last.signal,
                                                       action='industry.video.frame'))
            source.data = dict(source.data, secondary=None, review_features=digest(features))
    for item in labels[:-1]:
        _change(client,path,'label',**item)
    original = _change(client,path,'authorize')
    assert original['candidate']['recommended']
    revision = original['version']
    assert _change(client,path,'publish')['active']
    _check_model(wid,revision)
    decision = _change(client,path,'label',**labels[-1])
    engine().dispose()
    keep = case=='consistent'
    assert decision['active'] is keep
    if degraded and keep:
        for field in ('train_positive', 'train_negative', 'holdout_positive', 'holdout_negative'):
            assert decision['candidate'][field] == original['candidate'][field]
    _check_model(wid,revision if keep else None)
    with Session(engine()) as db:
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        grant = db.get(IndustryObservationGrant,row.grant_id)
        p = Principal(row.actor_id,wid,'admin','')
        check,_ = _learn(db,p,grant,row,revision,verify=True)
        book = db.scalar(select(FireBook).filter_by(workspace_id=wid))
        if keep:
            assert check == book.data['active']
        else:
            assert not book.data.get('active') and not book.data.get('history')
            assert not check or not check['recommended']
            assert '原补查规则' in decision['note']


def test_rollback_after_supplement_association_cannot_reintroduce_contamination(client,station):
    wid,url,current,_,_ = station
    path = _endpoint(url,current)
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels = _seed(db,wid)
    for item in labels[:-1]:
        _change(client,path,'label',**item)
    old = _change(client,path,'authorize')
    assert _change(client,path,'publish')['active']
    newer = _change(client,path,'label',**labels[-1])
    assert _change(client,path,'publish')['previous']
    _check_model(wid,newer['version'])
    # Restore an association that was missing when both versions were evaluated.
    # The late label is positive and has no position, so a score veto alone
    # would let the mixed case travel back into the historical version.
    with Session(engine()) as db, db.begin():
        clear = next(x for x in labels[:-1] if x['label']=='clear')
        db.get(FireFrame,labels[-1]['frame_id']).task_id = db.get(FireFrame,clear['frame_id']).task_id
        book = db.scalar(select(FireBook).filter_by(workspace_id=wid))
        assert book.data['history'][-1]['revision']==old['version']
    engine().dispose()
    after = _change(client,path,'rollback')
    assert not after['active'] and not after['previous']
    assert not after['candidate'] and after['needs_evaluation']
    assert client.post(path,json=dict(request_id=str(uuid4()),version=after['version'],
                                     action='publish')).status_code==409
    engine().dispose()
    _check_model(wid,None)
    with Session(engine()) as db:
        book = db.scalar(select(FireBook).filter_by(workspace_id=wid))
        assert not book.data.get('history') and not book.data.get('active')
        assert dict(db.execute(select(FireFrame.id,FireFrame.label).filter_by(workspace_id=wid)).all())[
            labels[-1]['frame_id']]=='smoke'
