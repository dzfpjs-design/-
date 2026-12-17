"""Unalerted pictures must never become incidents, training rows or field evidence."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents import fire_sampling as sampling, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_review import FireBook
from generic_agents.fire_sampling import SpotFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Observation, now
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _endpoint, _media, _seed
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


def _sample(client,path,start=True):
    token=_ok(client.get(path))['sampling']['token']
    return _change(client,path,'start_sampling' if start else 'stop_sampling',consent=token)


def _due(wid):
    with Session(engine()) as db, db.begin():
        row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        row.due=now()


def _quiet(wid,monkeypatch,i=2):
    _due(wid)
    monkeypatch.setattr(worker,'capture',lambda *a:[(now(),_media(i))])
    monkeypatch.setattr(worker,'infer',lambda *a:[dict(**_frame(),alarm=False,
        category='clear',reason='未达到告警线')])
    assert worker.watch_once(wid)


def _read(client,path,view='spot'):
    return _ok(client.get(path+'?view='+view))


def test_independent_image_review_retry_and_camera_scope(client,station,monkeypatch):
    wid,url,current,change,_=station
    path=_endpoint(url,current)
    _quiet(wid,monkeypatch)
    assert not _read(client,path)['spot']
    assert client.post(path,json=dict(action='start_sampling',version=0,request_id=str(uuid4()))).status_code==409
    assert _sample(client,path)['sampling']['until']
    _quiet(wid,monkeypatch,3)
    engine().dispose()
    data=_read(client,path)
    assert data['pending']==data['reviewed']==data['checked']==0
    assert current()['pending_spot']==1
    frame,=data['frames']
    assert 'score' not in frame and 'reason' not in frame
    image=path+'/spot/'+frame['id']
    assert 'no-store' in client.get(image).headers['cache-control']
    assert client.get(image).content==_media(3)
    assert client.get(path+'/'+frame['id']).status_code==404
    _quiet(wid,monkeypatch,4)
    assert _read(client,path)['spot']==1
    label=dict(frame_id=frame['id'],label='smoke')
    assert client.post(path,json=dict(action='label',version=data['version'],
        request_id=str(uuid4()),**label)).status_code==404
    after=_change(client,path,'spot_label',**label)
    assert not after['candidate'] and after['sampling']['smoke']==1 and after['spot']==0
    assert current()['pending_spot']==0 and _read(client,path,'missed')['frames'][0]['id']==frame['id']
    assert not _read(client,path,'checked')['frames'][0]['next_alarm']
    with Session(engine()) as db:
        for model in (IndustryTask,IndustryAlarm,Observation):
            assert not db.scalar(select(func.count(model.id)).where(model.workspace_id==wid))
        assert db.scalar(select(FireBook).filter_by(workspace_id=wid)).data=={}
    _change(client,path,'spot_label',frame_id=frame['id'],label='uncertain')
    engine().dispose()
    assert _read(client,path,'checked')['sampling']['unsure']==1
    assert _read(client,path,'missed')['frames']==[]
    assert not _sample(client,path,False)['sampling']['until']
    _ok(change('stop'))
    assert client.get(image).status_code==409
    _ok(change('start'))
    assert _read(client,path)['checked']==1 and not _read(client,path)['sampling']['until']
    with Session(engine()) as db, db.begin():
        db.scalar(select(SpotFrame).filter_by(workspace_id=wid)).scope='a'*64
    assert client.get(image).status_code==404
    assert _read(client,path)['checked']==0


def test_no_consent_after_capture_or_manual_sampling_and_failure_isolation(client,station,monkeypatch):
    wid,url,current,change,_=station
    path=_endpoint(url,current)
    before=now()
    _sample(client,path)
    with monkeypatch.context() as patch:
        patch.setattr(worker,'capture',lambda *a:[(before,_media(1))])
        patch.setattr(worker,'infer',lambda *a:[dict(**_frame(),alarm=False,category='clear',reason='未报警')])
        assert worker.watch_once(wid)
        assert not _read(client,path)['spot']
        _ok(change('check'))
        patch.setattr(worker,'capture',lambda *a:[(now(),_media(2))])
        assert worker.watch_once(wid)
        assert not _read(client,path)['spot']
    with monkeypatch.context() as patch:
        def crash(db,*args):
            # Simulate an error after staging. The read must still commit.
            sampling_original(db,*args)
            raise OSError('disk')
        sampling_original=sampling.collect
        patch.setattr(sampling,'collect',crash)
        _quiet(wid,patch)
        data=_read(client,path)
        assert data['sampling']['failed'] and not data['spot']
        assert not current()['issue'] and not current()['latest']['alarm']
    _quiet(wid,monkeypatch,5)
    assert _read(client,path)['spot']==1 and not _read(client,path)['sampling']['failed']
    with Session(engine()) as db, db.begin():
        frame=db.scalar(select(SpotFrame).filter_by(workspace_id=wid))
        frame.image=_media(6)
        identity=frame.id
    assert client.get(path+'/spot/'+identity).status_code==409
    assert client.post(path,json=dict(action='spot_label',version=_read(client,path)['version'],
      request_id=str(uuid4()),frame_id=identity,label='clear')).status_code==409
    assert _read(client,path)['checked']==0


def test_sample_veto_and_revert_never_inflate_incident_counts(client,station,monkeypatch):
    wid,url,current,change,_=station
    path=_endpoint(url,current)
    _sample(client,path)
    assert worker.watch_once(wid)
    process(wid)
    assert not _read(client,path)['spot']
    with Session(engine()) as db, db.begin():
        labels=_seed(db,wid)
    for item in labels[:-1]:
        _change(client,path,'label',**item)
    initial=_change(client,path,'authorize')
    assert initial['candidate']['recommended']
    _quiet(wid,monkeypatch,15)
    spot,=_read(client,path)['frames']
    marked=_change(client,path,'spot_label',frame_id=spot['id'],label='smoke')
    assert marked['candidate']==initial['candidate'] and marked['comparison']['found']==1
    _change(client,path,'publish')
    engine().dispose()
    bad=_change(client,path,'spot_label',frame_id=spot['id'],label='clear')
    assert bad['blocked_by_sample'] and bad['comparison']['false']==1
    assert not bad['candidate']['recommended'] and not bad['active'] and not bad['previous']
    assert client.post(path,json=dict(action='publish',version=bad['version'],request_id=str(uuid4()))).status_code==409
    again=_change(client,path,'spot_label',frame_id=spot['id'],label='smoke')
    assert not again['active'] and again['candidate']==initial['candidate']
    with Session(engine()) as db, db.begin():
        db.scalar(select(SpotFrame).filter_by(workspace_id=wid)).image=b'broken'
    assert client.post(path,json=dict(action='publish',version=again['version'],request_id=str(uuid4()))).status_code==409
    assert not _read(client,path)['active']

def test_later_alarm_is_context_only_not_a_detected_event(client,station,monkeypatch):
    wid,url,current,_,_=station
    path=_endpoint(url,current)
    _sample(client,path)
    with monkeypatch.context() as patch:
        _quiet(wid,patch)
    frame,=_read(client,path)['frames']
    _change(client,path,'spot_label',frame_id=frame['id'],label='smoke')
    assert not _read(client,path,'missed')['frames'][0]['next_alarm']
    _due(wid)
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        sample=db.get(SpotFrame,frame['id'])
        alarm=db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid))
        stamp=sample.observed+timedelta(seconds=90)
        alarm.created_at=stamp
        identity=alarm.id
    data=_read(client,path,'missed')
    from datetime import datetime
    assert datetime.fromisoformat(data['frames'][0]['next_alarm'])==stamp
    assert data['pending']==data['reviewed']==0
    with Session(engine()) as db, db.begin():
        db.get(IndustryAlarm,identity).created_at=stamp+timedelta(minutes=9)
    assert not _read(client,path,'missed')['frames'][0]['next_alarm']


def test_sampling_stops_at_expiry_and_backlog_and_on_lost_permission(client,station,monkeypatch):
    wid,url,current,_,_=station
    path=_endpoint(url,current)
    _sample(client,path)
    with Session(engine()) as db, db.begin():
        row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        policy=row.data['sampling']
        row.data={**row.data,'sampling':{**policy,'until':(now()-timedelta(minutes=1)).isoformat()}}
    _quiet(wid,monkeypatch)
    assert not _read(client,path)['spot'] and not _read(client,path)['sampling']['until']
    _sample(client,path)
    with monkeypatch.context() as patch:
        patch.setattr(sampling,'MAX_PENDING',0)
        _quiet(wid,patch)
        assert not _read(client,path)['spot'] and _read(client,path)['sampling']['full']
    with Session(engine()) as db, db.begin():
        row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        row.data={**row.data,'sampling':{**row.data['sampling'],'owner':str(uuid4())}}
    _quiet(wid,monkeypatch)
    assert not _read(client,path)['spot'] and not _read(client,path)['sampling']['until']
