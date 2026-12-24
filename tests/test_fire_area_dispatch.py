"""One original, independent human assignments and no extra model vote."""
from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.models import Audit, Observation
from generic_agents.industry_task_models import IndustryTask, IndustryIncident
from tests.test_fire_same_photo import A, B, C, _media, _post, alarms, item, observe, shot, station, watch  # noqa: F401
from tests.test_setup_trial import _ok


def signed(client, station, observe, *, three=False):
    report = shot(A,B,C) if three else shot(A,B)
    (signal,parent), = observe(0,(1,report)).items()
    return _sign_alarm(client,station,signal,parent)


def _sign_alarm(client,station,signal,parent):
    _, url, current, _, _ = station
    path = url+'/tasks/'+parent
    assert 'area_dispatch' not in item(client,path,signal)
    who = client if _ok(client.get(path))['can_handle'] else current.staff
    _post(who,path,_ok(who.get(path)),'accept')
    version = _ok(who.get(path))['version']
    field = item(who,path,signal)['area_dispatch']
    assert field['token'] and field['locations'][0]['task_id'] is None
    command = dict(request_id=str(uuid4()),version=version,frame=signal,number=2,token=field['token'])
    return who,path,command


def test_one_photo_two_independent_locations_no_duplicate_model_hit(client,station,observe):
    wid, url, current, change, _ = station
    duty,path,command = signed(client,station,observe)
    def create(body):
        return _ok(duty.post(path+'/area-dispatch',json=body))
    result = create(command)
    assert result==create(command)==create(dict(command,request_id=str(uuid4())))
    signal = command['frame']
    parent = path.split('/')[-1]
    assert result['number']==2 and result['task_id']!=parent
    other = url+'/tasks/'+result['task_id']
    engine().dispose()
    assert alarms(wid)=={signal:parent}
    second = _ok(duty.get(other))
    assert second['urgent'] and second['status']=='pending'
    assert second['incident_evidence']['items']==[]
    origin = second['incident_evidence']['area_origin']
    assert origin['regions']==[dict(kind='primary',box=box) for box in (A,B)]
    assert origin['number']==2 and origin['task_id']==parent and origin['available']
    assert duty.get(other+'/frames/'+signal).status_code==404
    assert duty.get(path+'/area-photo').status_code==404
    assert duty.get(other+'/area-photo').content==duty.get(path+'/frames/'+signal).content==_media(1)
    assert _ok(duty.get(path))['version']==command['version']
    _post(duty,other,second,'accept')
    def locate(endpoint,lon):
        body=dict(request_id=str(uuid4()),version=_ok(duty.get(endpoint))['version'],
                  revision=0,longitude=lon,latitude=24.008,reason='现场复核')
        return _ok(duty.post(endpoint+'/place',json=body))
    assert locate(path,117.001)['revision']==1
    assert locate(other,117.008)['revision']==1
    engine().dispose()
    from generic_agents.industry_desk import IndustryDeskRecord
    with Session(engine()) as db:
        locations = {v.task_id:v.data['value']['lon'] for v in db.scalars(
            select(IndustryDeskRecord).filter_by(workspace_id=wid,kind='place'))}
        assert locations=={parent:117.001,result['task_id']:117.008}
    assert _ok(duty.get(path))['status']=='in_progress'
    status, = item(duty,path,signal)['area_dispatch']['locations']
    assert status['task_id']==second['id'] and status['status']=='in_progress'
    assert duty.get(other+'/area-photo').content==_media(1)
    _ok(change('stop'))
    assert duty.get(other+'/area-photo').status_code==404
    after = _ok(duty.get(other))['incident_evidence']['area_origin']
    assert after==dict(task_id=parent,number=2,available=False)
    assert alarms(wid)=={signal:parent}


def test_only_assignee_bound_alarm_and_primary_locations(client,station,observe):
    wid, url, current, stop, _ = station
    who,path,cmd=signed(client,station,observe,three=True)
    other = client if who is not client else current.staff
    route=path+'/area-dispatch'
    assert other.post(route,json=cmd).status_code==403
    for params,code in [(dict(number=1),422),(dict(number=4),409),(dict(version=cmd['version']+1),409),
                        (dict(token='1'*64),409),(dict(frame=str(uuid4())),409),(dict(number=True),422)]:
        assert who.post(route,json=dict(cmd,**params)).status_code==code
    with Session(engine()) as db:
        assert len(list(db.scalars(select(IndustryTask).filter_by(workspace_id=wid))))==1
    ok = _ok(who.post(route,json=cmd))
    assert who.post(route,json=dict(cmd,number=3)).status_code==409
    more = _ok(who.post(route,json=dict(cmd,number=3,request_id=str(uuid4()))))
    assert ok['task_id']!=more['task_id']
    assert len(alarms(wid))==1
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame',object_id=cmd['frame']))
        row.data = dict(row.data,other_primary=list(reversed(row.data['other_primary'])))
    assert who.get(url+'/tasks/'+ok['task_id']+'/area-photo').status_code==404
    assert who.post(route,json=dict(cmd,request_id=str(uuid4()))).status_code==409


def test_two_concurrent_requests_cannot_duplicate_dispatch(client,station,observe):
    wid, _, _, _, _ = station
    who,path,cmd=signed(client,station,observe)
    def send(i):
        return _ok(who.post(path+'/area-dispatch',json=dict(cmd,request_id=str(uuid4()))))
    with ThreadPoolExecutor(2) as pool:
        a,b=pool.map(send,[1,2])
    assert a==b
    with Session(engine()) as db:
        assert len(list(db.scalars(select(IndustryTask).filter_by(workspace_id=wid))))==2
        assert len(list(db.scalars(select(Observation).filter_by(workspace_id=wid))))==1
        assert len(list(db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.area.dispatched'))))==1
        child = db.scalar(select(IndustryIncident).filter_by(workspace_id=wid,task_id=a['task_id']))
        assert len(child.reports)==1


@pytest.mark.parametrize('damage',['switch','remove','audit'])
def test_inconsistent_referral_cannot_reassign_or_disclose_photo(client,station,observe,damage):
    wid,url,_,_,_ = station
    who,path,cmd = signed(client,station,observe,three=True)
    child = _ok(who.post(path+'/area-dispatch',json=cmd))['task_id']
    other = url+'/tasks/'+child
    with Session(engine()) as db, db.begin():
        if damage=='audit':
            row = db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.area.dispatched',object_id=child))
            row.data = dict(row.data,source='0'*64)
        else:
            case = db.scalar(select(IndustryIncident).filter_by(workspace_id=wid,task_id=child))
            report = dict(case.reports[0])
            previous = report.pop('area_origin')
            if damage=='switch':
                report['area_origin'] = dict(previous,number=3)
            case.reports = [report]
    assert who.get(other+'/area-photo').status_code==404
    evidence = _ok(who.get(other))['incident_evidence']
    assert 'area_origin' not in evidence and not evidence['items']
    assert 'area_dispatch' not in item(who,path,cmd['frame'])
    assert who.post(path+'/area-dispatch',json=dict(cmd,request_id=str(uuid4()))).status_code==409
    assert _ok(who.get(path))['status']=='in_progress'


def test_auxiliary_region_cannot_be_sent_as_an_independent_primary(client,station,observe):
    _,url,current,_,_ = station
    (signal,parent), = observe(0,(1,shot(A,cue=B))).items()
    path = url+'/tasks/'+parent
    who = client if _ok(client.get(path))['can_handle'] else current.staff
    accepted = _post(who,path,_ok(who.get(path)),'accept')
    assert 'area_dispatch' not in item(who,path,signal)
    body = dict(request_id=str(uuid4()),version=accepted['version'],frame=signal,number=2,token='0'*64)
    assert who.post(path+'/area-dispatch',json=body).status_code==409


def test_separate_field_result_does_not_close_or_feed_the_first_alarm(client,station,observe):
    from generic_agents.industry_worker import process_app
    wid,url,current,_,_ = station
    who,path,cmd = signed(client,station,observe)
    child = _ok(who.post(path+'/area-dispatch',json=cmd))['task_id']
    other = url+'/tasks/'+child
    parent = path.rsplit('/',1)[-1]
    assert observe(35,(2,shot(B,A)))=={cmd['frame']:parent}
    for _ in range(10):
        row = _ok(client.get(other))
        if row['status']=='completed':
            break
        state = (row.get('automation') or {}).get('state')
        if state=='queued':
            assert process_app(wid,url.rsplit('/',1)[-1])
            continue
        actor = client if row['can_handle'] else current.staff
        stage = row['coordination']['stage']
        extra = {}
        if stage in ('field','observe'):
            extra['findings'] = {'field' if stage=='field' else 'camera':'clear'}
        if stage=='decide':
            extra.update(evidence_token=row['incident_evidence']['token'],fire_action='exclude')
        accepted = _post(actor,other,row,'accept')
        _post(actor,other,accepted,'advance',note='位置二已核对，未见异常',**extra)
    engine().dispose()
    with Session(engine()) as db:
        first,second = db.get(IndustryTask,parent),db.get(IndustryTask,child)
        assert first.status=='in_progress' and first.version==cmd['version']
        assert not any(step.get('findings') for step in first.history)
        assert any(step.get('findings',{}).get('field')=='clear' for step in second.history)
        assert second.status=='completed'
    assert not _ok(who.get(other))['incident_evidence']['items']
    status, = item(who,path,cmd['frame'])['area_dispatch']['locations']
    assert status['status']=='completed' and status['task_id']==child
    assert _ok(who.post(path+'/area-dispatch',json=dict(cmd,request_id=str(uuid4()))))['task_id']==child
    assert alarms(wid)=={cmd['frame']:parent}


def _check_new_process(wid,who,path,cmd,child,enabled,picture):
    import json
    import subprocess
    import sys
    from hashlib import sha256
    from generic_agents.config import settings

    script = """
import json,sys
from hashlib import sha256
from fastapi.testclient import TestClient
from generic_agents.api import app
from tests.test_fire_cross_camera_browser import isolated
isolated()
wid,cookies,path,cmd,child,enabled,expected=json.load(sys.stdin)
with TestClient(app,cookies=cookies,headers={'X-Workspace-ID':wid}) as client:
    other=path.rsplit('/',1)[0]+'/'+child
    session=client.get('/api/session/restore',headers={'X-Session-Restore':'1'})
    assert session.status_code==200
    client.headers['X-CSRF-Token']=session.json()['csrf_token']
    existing=client.post(path+'/area-dispatch',json=cmd)
    assert existing.status_code==200, existing.status_code
    assert existing.json()['task_id']==child
    original=client.get(path).json()
    saved=client.get(other).json()
    assert original['status']==saved['status']=='in_progress'
    ref=saved['incident_evidence']['area_origin']
    assert ref['task_id']==original['id'] and ref['number']==2 and ref['available']==enabled
    picture=client.get(other+'/area-photo')
    if enabled:
        assert picture.status_code==200 and sha256(picture.content).hexdigest()==expected
    else:
        assert picture.status_code==404 and 'regions' not in ref
"""
    payload=json.dumps([wid,dict(who.cookies),path,cmd,child,enabled,sha256(picture).hexdigest()])
    subprocess.run([sys.executable,'-B','-c',script],input=payload,text=True,check=True,timeout=45,
                   env=dict(os.environ,GA_STORAGE_DIR=str(settings().storage_dir)))


@pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK')!='1',reason='Needs isolated local service storage')
def test_fresh_process_rejects_different_model_pins(client,station,observe):
    # This fixture's two synthetic pins deliberately differ from the runtime.
    wid,url,_,_,_ = station
    who,path,cmd = signed(client,station,observe)
    child = _ok(who.post(path+'/area-dispatch',json=cmd))['task_id']
    other = url+'/tasks/'+child
    _post(who,other,_ok(who.get(other)),'accept')
    assert who.get(other+'/area-photo').content==_media(1)
    _check_new_process(wid,who,path,cmd,child,False,_media(1))


@pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK')!='1' or os.getenv('GA_SMOKE_AREA_REPLAY')!='1',
                    reason='Needs isolated local service storage and Brison archive')
def test_fresh_process_keeps_both_assignments_but_not_revoked_photo_access(client,account,monkeypatch):
    from generic_agents.models import now
    from tests.test_fire_alarm_areas_browser import _picture
    from tests.test_industry_video import _station,process,worker
    picture = _picture(True)
    for live in _station(client,account):
        wid,url,current,change,_ = live
        monkeypatch.setattr(worker,'capture',lambda *args:[(now(),picture)])
        assert worker.watch_once(wid) and not current()['issue']
        process(wid)
        (signal,parent), = alarms(wid).items()
        who,path,cmd = _sign_alarm(client,live,signal,parent)
        child = _ok(who.post(path+'/area-dispatch',json=cmd))['task_id']
        other = url+'/tasks/'+child
        _post(who,other,_ok(who.get(other)),'accept')
        _check_new_process(wid,who,path,cmd,child,True,picture)
        _ok(change('stop'))
        _check_new_process(wid,who,path,cmd,child,False,picture)
        assert alarms(wid)=={signal:parent}
