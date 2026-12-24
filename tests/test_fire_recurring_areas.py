"""Cross-photo scheduling uses controlled observations, never field truth."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from uuid import uuid4

from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.fire_area_match import pairs,compatible
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Audit, Observation
from tests import test_fire_same_photo as replay
from tests.test_fire_same_photo import A,B,C,alarms,observe,station,watch,shot,item,_post  # noqa: F401
from tests.test_setup_trial import _ok


def textured(serial,pan=False):
    picture=Image.new('L',(192,108))
    picture.putdata([25+(140 if (x//24 + (y+x//3)//29 + pan)%2 else 0)+serial*3
                     for y in range(108) for x in range(192)])
    buf=BytesIO()
    picture.save(buf,format='JPEG')
    return buf.getvalue()


def test_ambiguous_areas_and_view_changes_are_not_candidates():
    assert compatible(textured(1),textured(2))
    assert not compatible(textured(1),textured(2,True))
    assert not compatible(textured(1),textured(1))
    assert not compatible(b'bad jpeg',textured(1))
    assert not compatible(replay._media(1),replay._media(2))
    assert pairs([A,B],[B,A],240)==[(0,1),(1,0)]
    for t in [-1,0,True,240.01,float('nan')]:
        assert not pairs([A],[A],t)
    assert not pairs([A,A],[A],5) and not pairs([A],[A,A],5)
    almost=[.26,.31,.33,.38]
    assert not pairs([A],[A,almost],60)


def _sign(client,current,path):
    who=client if _ok(client.get(path))['can_handle'] else current.staff
    _post(who,path,_ok(who.get(path)),'accept')
    return who


def _state(who,path,frame):
    return item(who,path,frame)['area_dispatch']


def _command(who,path,frame,decision=None,number=2):
    group=_state(who,path,frame)
    row=next(loc for loc in group['locations'] if loc['number']==number)
    command=dict(request_id=str(uuid4()),version=_ok(who.get(path))['version'],
                 token=group['token'],frame=frame,number=number)
    if decision:
        key=row['undo_token'] if decision=='unlink' else row['match']['token']
        command.update(decision=decision,match_token=key)
    return command


def _pair(client,station,observe,monkeypatch,*,dt=35,pan=False,child=False):
    _,url,current,_,_=station
    monkeypatch.setattr(replay,'_media',lambda i:textured(i,pan and i==2))
    alarm=observe(0,(1,shot(A,B) if child else shot(A)))
    (first,old),=alarm.items()
    earlier=url+'/tasks/'+old
    who=_sign(client,current,earlier)
    target=old
    if child:
        created=_ok(who.post(earlier+'/area-dispatch',json=_command(who,earlier,first)))
        target=created['task_id']
    both=observe(dt,(2,shot(C,B,A) if child else shot(B,A)))
    (second,new),=both.items()-alarm.items()
    assert old!=new
    path=url+'/tasks/'+new
    assert _sign(client,current,path) is who
    return who,path,second,earlier,first,target,both


def test_relink_and_separate_do_not_move_either_receipt(client,station,observe,monkeypatch):
    wid,url,current,_,_=station
    who,path,frame,old,first,target,both=_pair(client,station,observe,monkeypatch)
    route=path+'/area-dispatch'
    before=_ok(who.get(path))
    previous=_ok(who.get(old))
    assert who.post(route,json=_command(who,path,frame)).status_code==409
    command=_command(who,path,frame,'link')
    unrelated=current.staff if who is client else client
    reference=path+'/area-reference/'+frame+'/2/'+first
    assert who.get(reference).content==textured(1)
    assert unrelated.get(reference).status_code==404
    assert who.get(reference.replace('/2/','/3/')).status_code==404
    assert unrelated.post(route,json=command).status_code==403
    assert who.post(route,json=dict(command,match_token='0'*64)).status_code==409
    saved=_ok(who.post(route,json=command))
    assert who.get(reference).status_code==404
    assert saved==dict(task_id=target,linked=True,number=2)
    engine().dispose()
    assert _ok(who.post(route,json=command))==saved
    assert who.post(route,json=dict(command,request_id=str(uuid4()),decision='dispatch')).status_code==409
    assert who.post(route,json=dict(command,decision='dispatch')).status_code==409
    assert who.post(route,json=_command(who,path,frame)).status_code==409
    linked,=_state(who,path,frame)['locations']
    assert linked['task_id']==target and linked['linked']
    followup,=_ok(who.get(old))['incident_evidence']['area_followups']
    assert followup['task_id']==before['id'] and followup['number']==2
    for prior,endpoint,signal in [(before,path,frame),(previous,old,first)]:
        updated=_ok(who.get(endpoint))
        assert prior['version']==updated['version']
        assert prior['accepted_at']==updated['accepted_at']
        assert prior['incident_evidence']['token']==updated['incident_evidence']['token']
        assert [v['frame'] for v in updated['incident_evidence']['items'] if v.get('triggered')]==[signal]
    undo=_command(who,path,frame,'unlink')
    assert _ok(who.post(route,json=undo))['removed']
    assert _ok(who.post(route,json=undo))['removed']
    assert who.post(route,json=command).status_code==409
    assert who.post(route,json=dict(command,request_id=str(uuid4()))).status_code==409
    assert 'area_followups' not in _ok(who.get(old))['incident_evidence']
    one=_command(who,path,frame,'dispatch')
    alternate=_ok(who.post(route,json=one))
    assert alternate==_ok(who.post(route,json=one))
    assert alternate['task_id'] not in both.values()
    assert who.post(route,json=dict(undo,request_id=str(uuid4()))).status_code==409
    assert who.post(route,json=undo).status_code==409
    assert alarms(wid)==both
    with Session(engine()) as db:
        assert len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())==2
        assert len(db.scalars(select(IndustryTask).filter_by(workspace_id=wid)).all())==3


def test_matching_child_and_primary_are_separate_and_both_keep_their_photos(client,station,observe,monkeypatch):
    wid,url,_,change,_=station
    who,path,frame,old,first,target,both=_pair(client,station,observe,monkeypatch,child=True)
    child=url+'/tasks/'+target
    pending,other=_state(who,path,frame)['locations']
    assert pending['match']['task_id']==target and pending['match']['number']==2
    assert other['match']['task_id']==both[first] and other['match']['number']==1
    assert pending['match']['frame']==other['match']['frame']==first
    broken=_command(who,path,frame,'link')
    assert who.post(path+'/area-dispatch',json=dict(broken,number=3)).status_code==409
    assert _ok(who.post(path+'/area-dispatch',json=broken))['task_id']==target
    assert _ok(who.post(path+'/area-dispatch',json=_command(who,path,frame,'link',3)))['task_id']==both[first]
    engine().dispose()
    child_state=_ok(who.get(child))['incident_evidence']
    assert child_state['items']==[]
    later=child_state['area_origin']['followup']
    assert later['box']==B and later['frame']==frame and later['source_task_id']==both[frame]
    assert who.get(child+'/area-photo').content==textured(1)
    assert who.get(child+'/frames/'+frame).status_code==404
    assert who.get(path+'/frames/'+frame).content==textured(2)
    reference=child+'/area-reference/'+first+'/2/'+frame
    assert who.get(reference).content==textured(2)
    assert who.get(reference.replace('/2/','/3/')).status_code==404
    _ok(change('stop'))
    assert who.get(child+'/area-photo').status_code==404
    assert 'followup' not in _ok(who.get(child))['incident_evidence']['area_origin']
    assert who.get(reference).status_code==404
    # The opening task retains its independently authorized historical record.
    assert who.get(path+'/frames/'+frame).content==textured(2)
    assert alarms(wid)==both


@pytest.mark.parametrize('dt,pan',[(35,True),(270,False)])
def test_same_coordinates_are_insufficient_after_a_pan_or_long_gap(client,station,observe,monkeypatch,dt,pan):
    who,path,frame,_,_,_,_=_pair(client,station,observe,monkeypatch,dt=dt,pan=pan)
    row,=_state(who,path,frame)['locations']
    assert not row.get('match')
    cmd=_command(who,path,frame)
    assert who.post(path+'/area-dispatch',json=dict(cmd,decision='link',match_token='1'*64)).status_code==409
    assert _ok(who.post(path+'/area-dispatch',json=cmd))['task_id']


def test_match_must_still_be_authenticated_on_commit(client,station,observe,monkeypatch):
    wid,_,_,change,_=station
    who,path,frame,old,first,_,both=_pair(client,station,observe,monkeypatch)
    cmd=_command(who,path,frame,'link')
    with Session(engine()) as db, db.begin():
        receipt=db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=first,action='industry.video.frame'))
        receipt.data=dict(receipt.data,alarm_areas_key='0'*64)
    assert who.post(path+'/area-dispatch',json=cmd).status_code==409
    assert 'match' not in _state(who,path,frame)['locations'][0]
    _ok(change('stop'))
    assert who.post(path+'/area-dispatch',json=cmd).status_code==409
    assert alarms(wid)==both


def test_exactly_one_concurrent_choice_and_no_tampered_reverse_link(client,station,observe,monkeypatch):
    wid,_,_,_,_=station
    who,path,frame,old,_,_,both=_pair(client,station,observe,monkeypatch)
    cmd=_command(who,path,frame,'link')
    route=path+'/area-dispatch'
    with ThreadPoolExecutor(2) as pool:
        pending=[pool.submit(who.post,route,json=dict(cmd,request_id=str(uuid4()))) for _ in range(2)]
        assert sorted(r.result().status_code for r in pending)==[200,409]
    with Session(engine()) as db, db.begin():
        events=db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.area.reference')).all()
        assert len(events)==1
        events[0].data=dict(events[0].data,target=both[frame])
    assert 'area_followups' not in _ok(who.get(old))['incident_evidence']
    assert 'area_dispatch' not in item(who,path,frame)
    assert who.post(route,json=dict(cmd,request_id=str(uuid4()),decision='dispatch')).status_code==409
    assert alarms(wid)==both


def _verify_restart(wid,who,path,old,frame,first,command,linked):
    import json
    import subprocess
    import sys
    from generic_agents.config import settings

    # The new server restores the session and reads both tasks from PostgreSQL.
    # No process-local patches, captured browser state or camera fixture needed.
    script = """
import json,sys
from fastapi.testclient import TestClient
from generic_agents.api import app
from tests.test_fire_cross_camera_browser import isolated
isolated()
wid,cookies,path,old,frame,first,command,linked=json.load(sys.stdin)
with TestClient(app,cookies=cookies,headers={'X-Workspace-ID':wid}) as client:
    session=client.get('/api/session/restore',headers={'X-Session-Restore':'1'})
    assert session.status_code==200
    client.headers['X-CSRF-Token']=session.json()['csrf_token']
    saved=client.post(path+'/area-dispatch',json=command)
    assert saved.status_code==200
    assert saved.json()['linked' if linked else 'removed']
    newer=client.get(path).json()
    earlier=client.get(old).json()
    assert newer['status']==earlier['status']=='in_progress'
    source=next(v for v in newer['incident_evidence']['items'] if v.get('frame')==frame)
    location,=source['area_dispatch']['locations']
    reverse=earlier['incident_evidence'].get('area_followups',[])
    if linked:
        assert location['linked'] and location['task_id']==earlier['id']
        assert len(reverse)==1 and reverse[0]['task_id']==newer['id']
    else:
        assert not reverse and not location['task_id'] and location['match']['task_id']==earlier['id']
    ref=client.get(path+'/area-reference/'+frame+'/2/'+first)
    assert ref.status_code==(404 if linked else 200)
"""
    data=[wid,dict(who.cookies),path,old,frame,first,command,linked]
    subprocess.run([sys.executable,'-B','-c',script],input=json.dumps(data),text=True,check=True,
                   timeout=50,env=dict(os.environ,GA_STORAGE_DIR=str(settings().storage_dir)))


@pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK')!='1',reason='Requires isolated local service')
def test_cross_photo_link_and_undo_survive_new_service_process(client,account,monkeypatch):
    from contextlib import contextmanager
    from sqlalchemy import func,update
    from generic_agents import models
    from tests.test_industry_video import _station,process,worker

    with contextmanager(_station)(client,account) as live:
        wid,url,current,_,_=live

        def send(i,result):
            # Force another scheduled read now. Two different controlled pictures
            # and known locations exercise the operator decision, not AI accuracy.
            with Session(engine()) as db, db.begin():
                db.execute(update(worker.Watch).filter_by(workspace_id=wid).values(due=func.clock_timestamp()))
            monkeypatch.setattr(worker,'capture',lambda *a:[(models.now(),textured(i))])
            monkeypatch.setattr(worker,'infer',lambda *a:[result])
            assert worker.watch_once(wid) and not current()['issue']
            signal=current()['latest']['signal']
            process(wid)
            return signal,url+'/tasks/'+alarms(wid)[signal]

        first,old=send(1,shot(A))
        who=_sign(client,current,old)
        frame,path=send(2,shot(B,A))
        assert path!=old and _sign(client,current,path) is who
        for decision in ('link','unlink'):
            command=_command(who,path,frame,decision)
            _ok(who.post(path+'/area-dispatch',json=command))
            engine().dispose()
            _verify_restart(wid,who,path,old,frame,first,command,decision=='link')
        assert len(alarms(wid))==2
