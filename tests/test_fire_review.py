"""Real API and storage, controlled media and labels, no field measurements."""
from datetime import timedelta
from io import BytesIO
from uuid import uuid4
from zoneinfo import ZoneInfo

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.evidence import save_evidence
from generic_agents.fire_review import FireFrame, FireBook, boost, register
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Observation, now
from generic_agents.security import Principal
from tests.test_fire_learning import _frame
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


def _media(i):
    buf=BytesIO()
    Image.new('RGB',(128,96),(10,15*i,240)).save(buf,'JPEG')
    return buf.getvalue()


def _archive(task):
    task.status='completed'
    task.current_step_id=task.accepted_by=task.accepted_at=None
    task.completed_at=now()
    task.history=[{'findings':{'field':'clear'},'role':'现场人员','step_id':'field',
                   'completed_at':task.completed_at.isoformat()}]


def _endpoint(url,current):
    return url+'/video-watch/'+current()['grant_id']+'/review'


def _change(client,endpoint,action,**values):
    data=_ok(client.get(endpoint))
    payload=dict(request_id=str(uuid4()),version=data['version'],action=action,**values)
    _ok(client.post(endpoint,json=payload))
    _ok(client.post(endpoint,json=payload))
    assert client.post(endpoint,json={**payload,'request_id':str(uuid4())}).status_code==409
    return _ok(client.get(endpoint))


def test_pending_review_revisit_and_revocation(client,station,monkeypatch):
    wid,url,current,change,_=station
    path=_endpoint(url,current)
    assert worker.watch_once(wid)
    process(wid)
    assert _ok(client.get(path))['pending']==0
    task,=_ok(client.get(url+'/tasks'))['items']
    route=url+'/tasks/'+task['id']
    _ok(client.post(route+'/place',json=dict(version=_ok(client.get(route))['version'],revision=0,
        request_id=str(uuid4()),latitude=24.009,longitude=117.,reason='巡护点定位')))
    monkeypatch.setattr(worker,'capture',lambda *a:[(now(),_media(2))])
    monkeypatch.setattr(worker,'infer',lambda *a:[dict(**_frame(),alarm=False,
        category='weak',reason='未达告警线')])
    _ok(change('check'))
    assert worker.watch_once(wid)
    process(wid)
    assert _ok(client.get(path))['pending']==0
    with Session(engine()) as db, db.begin():
        _archive(db.get(IndustryTask,task['id']))
    data=_ok(client.get(path))
    assert data['pending']==2 and not data['learning']
    frame=data['frames'][0]
    assert frame['score']==.35 and frame['field']=='未见异常'
    image=path+'/'+frame['id']
    assert client.get(image).content==_media(2)
    assert client.get(path+'/'+str(uuid4())).status_code==404
    result=_change(client,path,'label',frame_id=frame['id'],label='uncertain')
    assert result['reviewed']==1 and not result['candidate']
    before=_change(client,path,'authorize')
    assert before['learning'] and not before['candidate']
    engine().dispose()
    assert _ok(client.get(path+'?view=reviewed'))['frames'][0]['label']=='uncertain'
    assert client.post(path,json=dict(action='publish',version=before['version'],request_id=str(uuid4()))).status_code==409
    _ok(change('stop'))
    assert client.get(image).status_code==409
    _ok(change('start'))
    latest=_ok(client.get(path))
    assert latest['reviewed']==1 and not latest['learning']


def _seed(db,wid):
    """Enough independent, labelled groups to exercise release mechanics only."""
    from generic_agents.industry_preview import load_app
    row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
    grant=db.get(IndustryObservationGrant,row.grant_id)
    original=db.scalar(select(IndustryTask).filter_by(workspace_id=wid))
    p=Principal(row.actor_id,wid,'admin','')
    app=load_app(db,p,grant.app_id)
    stages=app['coordination'][original.business_key]
    field=next(key for key,stage in stages.items() if stage=='field')
    remaining={True:[True,False,True,False],False:[True,False,True,False,True]}
    labels=[]
    for day in range(1,500):
        stamp=now()-timedelta(days=day)
        local=stamp.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
        split=int(digest([row.channel_id,local])[:8],16)%3==0
        if not remaining[split]:
            continue
        smoke=remaining[split].pop(0)
        task=IndustryTask(workspace_id=wid,app_id=grant.app_id,release_id=grant.release_id,
            created_at=stamp,created_by=p.user_id,subject=original.subject,title='核查',
            business_key=original.business_key,urgent=True)
        _archive(task)
        task.history[0]['step_id']=field
        observation=Observation(workspace_id=wid,entity_id=grant.entity_id,source_id=grant.source_id,
            status='processed',source_record_id=str(uuid4()),processing_version='1',observed_at=stamp)
        db.add_all([task,observation])
        photo=save_evidence(db,p,_media(len(labels)+1),'image/jpeg')
        db.flush()
        register(db,row,grant,observation.id,stamp,photo,
                 dict(_frame(smoke=smoke),reason='复查'),{'task_id':task.id})
        db.flush()
        frame=db.scalar(select(FireFrame).filter_by(signal=observation.id))
        labels.append(dict(frame_id=frame.id,label='smoke' if smoke else 'clear',
                           reserve=not split and not remaining[split]))
        if len(labels)==9:
            return sorted(labels, key=lambda item:item.pop('reserve'))
    raise AssertionError('insufficient distinct camera days')


def _check_model(wid,revision):
    with Session(engine()) as db:
        row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        grant=db.get(IndustryObservationGrant,row.grant_id)
        entries=[dict(_frame(),alarm=False),dict(_frame(),alarm=True)]
        boost(db,row,grant,entries)
        assert entries[0].get('model_revision')==revision and not entries[0]['alarm']
        assert not entries[1].get('learned') and entries[1]['alarm']


def test_learning_opt_in_refresh_rollback_correction_and_withdrawal(client,station):
    wid,url,current,_,_=station
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db, db.begin():
        labels=_seed(db,wid)
    path=_endpoint(url,current)
    for item in labels[:-1]:
        assert not _change(client,path,'label',**item)['candidate']
    first=_change(client,path,'authorize')
    assert first['candidate']['recommended'] and first['candidate']['candidate_hits']>=2
    assert _change(client,path,'publish')['active']
    engine().dispose()
    _check_model(wid,first['version'])
    second=_change(client,path,'label',**labels[-1])
    assert _change(client,path,'publish')['previous']
    _check_model(wid,second['version'])
    assert _change(client,path,'rollback')['active']
    _check_model(wid,first['version'])
    assert not _change(client,path,'rollback')['active']
    _check_model(wid,None)
    assert _change(client,path,'publish')['active']
    assert not _change(client,path,'revoke')['active']
    _check_model(wid,None)
    assert _change(client,path,'authorize')['candidate']['recommended']
    assert _change(client,path,'publish')['active']
    _change(client,path,'label',frame_id=labels[0]['frame_id'],label='uncertain')
    _check_model(wid,None)
    with Session(engine()) as db:
        book=db.scalar(select(FireBook).filter_by(workspace_id=wid))
        assert not book.data.get('history')
