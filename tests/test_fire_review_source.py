"""Admission of controlled worker observations. No real incident or field label."""
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.fire_review_source import capture
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Audit, Observation
from generic_agents.security import Principal
from tests.test_fire_onset_locations import window  # noqa: F401
from tests.test_industry_video import station  # noqa: F401


def test_worker_capture_ignores_replay_foreign_and_changed_sources(window):  # noqa: F811
    wid, _, fid, _, _ = window
    with Session(engine()) as db:
        watch = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        grant = db.get(IndustryObservationGrant,watch.grant_id)
        p = Principal(watch.actor_id,wid,'admin','')
        frame = db.get(FireFrame,fid)
        obs = db.get(Observation,frame.signal)
        source = db.scalar(select(Audit).filter_by(workspace_id=wid,
                           object_id=frame.signal,action='industry.video.frame'))

        def check():
            return capture(db,p,watch,grant,obs,frame)

        original = check()
        assert original
        for obj, changes in (
            (obs, {'replay':True}), (obs, {'origin_kind':'public'}),
            (obs, {'attributes':dict(obs.data['attributes'],simulated=True)}),
            (obs, {'original_request':dict(obs.data['original_request'],test_only=True)}),
            (frame, {'features':dict(frame.data['features'],box=[.2,.2,.3,.3])}),
            (source, {'receipt':str(uuid4())}), (source, {'secondary':-1}),
            (source, {'alarm_watch':'old camera'}), (source, {'review_features':None}),
            (source, {'view_changed':True}), (source, {'watch':str(uuid4())}),
            (source, {'view_unverified':True,'picture_issue':'limited'}),
            (source, {'picture_issue':'unconfirmed'}),
        ):
            previous = obj.data
            obj.data = dict(previous,**changes)
            db.flush()
            assert check() is None,list(changes)
            obj.data = previous
            db.flush()
        assert check() == original


def test_explicit_replay_never_promotes_and_prevents_rollback(client,station):  # noqa: F811
    from generic_agents.industry_video_worker import watch_once
    from tests.test_fire_review import _seed, _change, _endpoint, _check_model
    from tests.test_industry_video import process
    from tests.test_setup_trial import _ok

    wid,url,current,_,_=station
    assert watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels=_seed(db,wid)
        identity=db.get(FireFrame,labels[0]['frame_id']).signal
    path=_endpoint(url,current)

    def replay(value):
        with Session(engine()) as db, db.begin():
            obs=db.get(Observation,identity)
            data=dict(obs.data)
            if value:
                data['replay']=True
            else:
                data.pop('replay',None)
            obs.data=data
        engine().dispose()

    for label in labels[:-1]:
        _change(client,path,'label',**label)
    replay(True)
    unsafe=_change(client,path,'authorize')
    assert '已排除' in unsafe['note'] and not unsafe['candidate']
    assert unsafe['reviewed']==8
    _change(client,path,'revoke')
    replay(False)
    allowed=_change(client,path,'authorize')
    assert allowed['candidate']['recommended']
    replay(True)
    req=dict(action='publish',version=allowed['version'],request_id=str(uuid4()))
    assert client.post(path,json=req).status_code==409
    _check_model(wid,None)
    replay(False)
    assert _change(client,path,'publish')['active']
    _change(client,path,'label',**labels[-1])
    assert _change(client,path,'publish')['previous']
    replay(True)
    _check_model(wid,None)
    paused=_ok(client.get(path))
    assert paused['suspended'] and not paused['active'] and not paused['previous']
    assert not paused['candidate']['recommended']
    replay(False)
    assert _ok(client.get(path))['active']
    replay(True)
    state=_change(client,path,'rollback')
    assert not state['active'] and not state['previous']
    _check_model(wid,None)
    assert _ok(client.get(path+'?view=reviewed'))['reviewed']==9


def test_serving_checks_original_without_retraining_and_respects_stop(client,station,monkeypatch):  # noqa: F811
    from generic_agents import fire_learning, fire_review, fire_review_source
    from generic_agents.config import settings
    from generic_agents.industry_video_worker import watch_once
    from tests.test_fire_review import _seed, _change, _endpoint, _check_model
    from tests.test_industry_video import process
    from tests.test_setup_trial import _ok

    wid,url,current,_,_=station
    assert watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels=_seed(db,wid)
        frame=db.get(FireFrame,labels[0]['frame_id'])
        photo=settings().storage_dir / wid / (frame.data['sha']+'.bin')
    path=_endpoint(url,current)
    for label in labels[:-1]:
        _change(client,path,'label',**label)
    first=_change(client,path,'authorize')
    assert _change(client,path,'publish')['active']

    def fail(*args,**kwargs):
        raise RuntimeError('optional verification failed')

    monkeypatch.setattr(fire_learning,'train',fail)
    _check_model(wid,first['version'])
    with monkeypatch.context() as patch:
        patch.setattr(fire_review_source,'capture',fail)
        _check_model(wid,None)
    with monkeypatch.context() as patch:
        patch.setattr(fire_review,'_LIVE_VERIFY_SECONDS',0)
        _check_model(wid,None)

    original=photo.read_bytes()
    try:
        photo.write_bytes(bytes([original[0]^1])+original[1:])
        engine().dispose()
        _check_model(wid,None)
        paused=_ok(client.get(path))
        assert paused['suspended'] and not paused['active'] and not paused['candidate']['recommended']
        photo.write_bytes(original)
        _check_model(wid,first['version'])
        photo.unlink()
        _check_model(wid,None)
        assert _ok(client.get(path))['suspended']
        assert not _change(client,path,'restore_default')['active']
    finally:
        photo.write_bytes(original)
    engine().dispose()
    _check_model(wid,None)
    state=_ok(client.get(path))
    assert not state['active'] and not state['suspended']
