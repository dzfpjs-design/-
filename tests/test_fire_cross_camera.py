"""Independent receipts must stay actionable when two camera fields overlap."""
from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.models import MediaChannel,MediaGateway,Job,now
from tests.test_fire_camera_pairs import command
from tests.test_fire_continuity import alarms
from tests.test_fire_obscured_evidence import picture
from tests.test_industry_video import station,worker,engine,process_once,process_workspace
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest,publish


def two_sources(client,station,monkeypatch,images=None,reverse=False,simultaneous=False):
    wid,url,current,_,sensor = station
    endpoint = url+'/video-watch'
    source = publish(client,manifest('source',name='second_hill_camera',allowed_agent_roles=['perception'],
        description='西山摄像头',execution={'adapter':'upload'},
        specification={'source_type':'camera','timezone':'UTC'}))
    with Session(engine()) as db,db.begin():
        grant = db.get(IndustryObservationGrant,current()['grant_id'])
        other = dict(sensor,source_id=source['id'],extractor_id=grant.extractor_id,
                     source='camera',metric='smoke_probability',threshold=.5,camera_view=grant.data['camera_view'])
        gateway = db.scalar(select(MediaGateway).filter_by(workspace_id=wid))
        db.add(MediaChannel(workspace_id=wid,gateway_id=gateway.id,path='west',
                            data=dict(name='西山',read_authorized=True,generation=1)))
    _ok(client.put(url+'/observation-grants',json=other))
    row, = [r for r in _ok(client.get(endpoint))['rows'] if r['name']=='西山摄像头']
    def update(action):
        record, = [v for v in _ok(client.get(endpoint))['rows'] if v['grant_id']==row['grant_id']]
        data = {k:record[k] for k in ('version','grant_id','grant_version')}
        if action=='start':
            ch, = [v for v in record['channels'] if v['name']=='西山']
            data.update(channel_id=ch['id'],monitoring_consent=ch['monitoring_consent'])
        return _ok(client.put(endpoint,json=dict(data,action=action)))
    update('start')
    photos = images or [picture(48),picture(160)]
    visits = []
    moments = []
    if simultaneous:
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        rendezvous = Barrier(2,action=lambda:moments.append(now()),timeout=6)
    def capture(gateway,channel,*args):
        visits.append(channel.path)
        if simultaneous:
            rendezvous.wait()
        return [(moments[0] if simultaneous else now(),photos[0 if channel.path=='hill' else 1])]
    monkeypatch.setattr(worker,'capture',capture)
    if simultaneous:
        with ThreadPoolExecutor(2) as pool:
            assert all(pool.map(worker.watch_once,[wid,wid]))
        assert sorted(visits)==['hill','west']
    else:
        assert worker.watch_once(wid) and worker.watch_once(wid)
        assert visits==['hill','west']
    with Session(engine()) as db:
        jobs = list(db.scalars(select(Job.id).filter_by(workspace_id=wid,status='queued',
                           kind='process_observation').order_by(Job.created_at)))
        assert len(jobs)==2
    for job in reversed(jobs) if reverse else jobs:
        assert process_once(job_id=job,workspace_id=wid,kinds=['process_observation'],deliver=False)
        process_workspace(wid)
    signals = alarms(wid)
    assert len(signals)==len(set(signals.values()))==2
    tasks = url+'/tasks/'
    details = [_ok(client.get(tasks+task)) for task in signals.values()]
    newer, = [v['id'] for v in details if '单独核查' in v['title']]
    older, = [k for k in signals.values() if k!=newer]
    duty = client if _ok(client.get(tasks+newer))['can_handle'] else current.staff
    return duty,tasks,older,newer,update


def test_parallel_watch_receipts_same_instant_are_independently_actionable(client,station,monkeypatch):
    duty,base,first,second,_ = two_sources(client,station,monkeypatch,simultaneous=True)
    pair, = _ok(duty.get(base+first))['incident_evidence']['camera_pairs']
    assert pair['seconds']==0 and pair['cross_camera']
    path = base+second+'/camera-pairs/'+first
    view = _ok(duty.get(path))
    a,b = view['items']
    assert a['observed_at']==b['observed_at'] and a['task']!=b['task']
    assert _ok(duty.post(path,json=command(view,'different')))['decision']=='different'
    assert _ok(duty.get(station[1]+'/alerts'))['total']==2


@pytest.mark.parametrize('reverse',[False,True])
def test_cross_camera_comparison_never_combines_tasks(client,station,monkeypatch,reverse):
    duty,base,first,second,update = two_sources(client,station,monkeypatch,reverse=reverse)
    wid,url,_,_,_ = station
    left = base+first+'/camera-pairs/'+second
    right = base+second+'/camera-pairs/'+first
    for task,peer in ((first,second),(second,first)):
        suggestion, = _ok(duty.get(base+task))['incident_evidence']['camera_pairs']
        assert suggestion['cross_camera'] and suggestion['peer']==peer and suggestion['seconds']>=0
    before = alarms(wid)
    view = _ok(duty.get(right))
    assert view['cross_camera'] and len(view['items'])==2 and view['can_edit']
    a,b = view['items']
    assert [a['task'],b['task']]==[first,second]
    assert (datetime.fromisoformat(a['observed_at'])>datetime.fromisoformat(b['observed_at']))==reverse
    assert (a if reverse else b)['camera_name']=='西山摄像头'
    assert duty.get(base+first+'/frames/'+b['frame']).status_code==404
    assert duty.get(base+second+'/frames/'+a['frame']).status_code==404
    marked = _ok(duty.post(right,json=command(view,'same')))
    engine().dispose()
    assert _ok(duty.get(left))==marked
    assert _ok(duty.get(url+'/alerts'))['total']==2 and alarms(wid)==before
    previous = command(marked,'undo')
    update('stop')
    gone = _ok(duty.get(left))
    assert gone['decision']=='same' and not gone['items']
    assert duty.post(left,json=previous).status_code==409
    undo = _ok(duty.post(left,json=command(gone,'undo')))
    assert not undo['decision'] and not undo['items']
    assert not _ok(duty.get(base+first))['incident_evidence'].get('camera_pairs')
    assert duty.post(right,json=command(undo)).status_code==409
    assert alarms(wid)==before


def test_each_camera_keeps_its_own_signed_regions_and_separate_consent(client,station,monkeypatch):
    from tests.test_fire_alarm_areas import reading,LEFT,MARKS
    results = iter([reading(),reading(box=LEFT,follow_up_box=LEFT,secondary_box=None)])
    monkeypatch.setattr(worker,'infer',lambda *args:[next(results)])
    duty,base,first,second,_ = two_sources(client,station,monkeypatch)
    path = base+second+'/camera-pairs/'+first
    pair = _ok(duty.get(path))
    a,b = pair['items']
    assert a['smoke_regions']==MARKS
    assert b['smoke_regions']==[dict(kind='primary',box=LEFT)]
    _ok(station[3]('stop'))
    assert duty.post(path,json=command(pair)).status_code==409
    assert not _ok(duty.get(path))['items']
    assert not _ok(duty.get(base+second))['incident_evidence'].get('camera_pairs')
    assert _ok(duty.get(station[1]+'/alerts'))['total']==2
