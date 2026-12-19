"""Isolated camera and PostgreSQL acceptance. Controlled pictures, never field data."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from generic_agents import fire_onset as onset, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.industry_worker import process_app
from generic_agents.models import Audit, MediaChannel, MediaGateway, now
from tests.test_fire_alert_display import _first
from tests.test_fire_review import _change, _endpoint, _media
from tests.test_industry_tasks import _post
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


def _start(client, station, enabled=True):
    wid, url, current, change, _ = station
    _ok(change('stop'))
    row = current()
    ch = row['channels'][0]
    api = url+'/video-watch'
    body = {k:row[k] for k in ('grant_id','version','grant_version')}
    body.update(action='start', channel_id=ch['id'], continuous=True, retain_before=enabled,
                monitoring_consent=ch['continuous_consent'])
    if enabled:
        assert client.put(api,json=body).status_code==409
        body['monitoring_consent'] = ch['history_consent']
        assert client.put(api,json=dict(body,continuous=False)).status_code in (409,422)
    _ok(client.put(api,json=body))
    assert current()['retain_before'] is enabled
    return wid, url, current


def _replay(monkeypatch):
    def segment(gateway, channel, deadline, validate, submit):
        validate()
        batch = Capture()
        for i in range(5):
            batch.append((now(),_media(i)))
            batch.media.append((10000*i,i+1))
        submit(batch)
    def predict(batch,*args):
        return [dict(smoke_probability=.81 if i==4 else .01, secondary_score=.85 if i==4 else .10,
                     alarm=i==4, follow_up=i==4, view_stable=True, category='broad' if i==4 else 'insufficient',
                     reason='疑似烟雾' if i==4 else '未见异常') for i in range(len(batch))]
    monkeypatch.setattr(worker,'read_segment',segment)
    monkeypatch.setattr(worker,'infer',predict)


def _close(client,url,current,task):
    route=url+'/tasks/'+task
    wid=_ok(client.get('/api/me'))['workspace_id']
    for _ in range(14):
        row=_ok(client.get(route))
        if row['status']=='completed':
            return
        if (row.get('automation') or {}).get('state')=='queued':
            assert process_app(wid,url.split('/')[-1])
            continue
        actor=client if row['can_handle'] else current.staff
        if row['status']=='pending':
            _post(actor,route,row,'accept')
        row=_ok(actor.get(route))
        stage=row['coordination']['stage']
        data={}
        if stage=='observe':
            data['findings']={'camera':'clear'}
        if stage=='field':
            data['findings']={'field':'clear'}
            if row['incident_evidence'].get('fire'):
                data['evidence_token']=row['incident_evidence']['token']
        if stage=='decide':
            choices=row['incident_evidence']['fire']['choices']
            data.update(evidence_token=row['incident_evidence']['token'],
                        fire_action='exclude' if 'exclude' in choices else 'recheck')
        note='请再次核查北坡现场。' if data.get('fire_action')=='recheck' else '已复核北坡，现场未见火情。'
        _post(actor,route,row,'advance',note=note,**data)
    raise AssertionError('Did not archive the incident')


def _book(client, url, current, task):
    _close(client,url,current,task)
    path = _endpoint(url,current)
    frame, = _ok(client.get(path))['frames']
    root = path+'/'+frame['id']+'/onset'
    assert client.get(root).status_code==404
    _change(client,path,'label',frame_id=frame['id'],label='smoke')
    archived, = _ok(client.get(path+'?view=reviewed'))['frames']
    assert archived.get('onset') and archived['id']==frame['id']
    return path, frame['id'], root


def test_alarm_photos_and_labels_survive_reconnect_then_block_on_revocation(client,station,monkeypatch):
    wid,url,current = _start(client,station)
    _replay(monkeypatch)
    assert worker.watch_once(wid)
    assert not current()['window_error']
    process(wid)
    body = _first(client,url)
    _ok(client.post(url+'/alerts/shown',json=body))
    _ok(current.staff.post(url+'/alerts/shown',json=_first(current.staff,url)))
    path,identity,root = _book(client,url,current,body['task_id'])
    assert current.staff.get(root).status_code==403
    assert current.staff.get(root+'/0').status_code==403
    data = _ok(client.get(root))
    assert data['opening'] and data['display_role']=='admin'
    assert data['admin_shown_at']==data['shown_at'] < data['assigned_shown_at']
    assert data['shown_at'] and data['posted_at'] and data['clear_at'] is None
    assert data['alarm_at']==data['smoke_at'] and len(data['frames'])==4
    for i in range(4):
        raw=client.get(root+'/'+str(i))
        assert raw.content==_media(i) and 'no-store' in raw.headers['cache-control']
    assert client.get(root+'/4').status_code==404

    for i,label in ((1,'uncertain'),(0,'clear'),(2,'smoke'),(2,None),(1,'smoke')):
        req=dict(request_id=str(uuid4()),version=data['version'],index=i,label=label)
        assert current.staff.post(root,json=req).status_code==403
        data=_ok(client.post(root,json=req))
        assert _ok(client.post(root,json=req))==data
        assert client.post(root,json=dict(req,index=3)).status_code==409
        assert client.post(root,json=dict(req,request_id=str(uuid4()))).status_code==409
        assert data['frames'][i]['label']==label
    assert data['clear_at']==data['frames'][0]['at'] and data['smoke_at']==data['frames'][1]['at']
    engine().dispose()
    assert _ok(client.get(root))==data
    with Session(engine()) as db:
        assert len(list(db.scalars(select(Audit).filter_by(workspace_id=wid,action=onset.EVENT))))==5
    _change(client,path,'label',frame_id=identity,label='uncertain')
    assert client.get(root+'/0').status_code==404
    _change(client,path,'label',frame_id=identity,label='smoke')
    assert client.post(root,json=dict(req,version=data['version'],request_id=str(uuid4()))).status_code==409
    assert _ok(client.get(root))['clear_at']==data['clear_at']
    _start(client,station)
    with Session(engine()) as db:
        rec = db.scalars(select(onset.FireWindow).filter_by(workspace_id=wid)).one()
        assert rec.images is None and rec.data['marks']=={'0':'clear','1':'smoke'}
    assert not any(f.get('onset') for f in _ok(client.get(path+'?view=reviewed'))['frames'])
    assert client.get(root+'/0').status_code in (404,409)


def test_tamper_blocks_images_and_writes(client,station,monkeypatch):
    wid,url,current=_start(client,station)
    _replay(monkeypatch)
    assert worker.watch_once(wid)
    process(wid)
    _,_,root=_book(client,url,current,_first(client,url)['task_id'])
    state=_ok(client.get(root))
    assert state['shown_at'] is None
    with Session(engine()) as db, db.begin():
        rec=db.scalars(select(onset.FireWindow).filter_by(workspace_id=wid)).one()
        rec.images=rec.images[:-1]
    assert client.get(root+'/0').status_code==409
    assert client.post(root,json=dict(version=state['version'],request_id=str(uuid4()),
                                      index=0,label='clear')).status_code==409


@pytest.mark.parametrize('enabled',[False,True])
def test_no_history_without_consent_or_on_storage_failure(client,station,monkeypatch,enabled):
    calls=[]
    def fail(db,*args):
        calls.append(1)
        db.execute(text('SELECT 1/0'))  # A real failed PostgreSQL subtransaction.
    monkeypatch.setattr(onset,'retain',fail)
    _replay(monkeypatch)
    wid,url,current=_start(client,station,enabled)
    assert worker.watch_once(wid)
    assert current()['frame']['alarm'] and bool(current()['window_error'])==enabled
    assert len(calls)==int(enabled)
    with Session(engine()) as db:
        assert db.scalar(select(onset.FireWindow).filter_by(workspace_id=wid)) is None
    process(wid)
    assert _ok(client.get(url+'/alerts'))['total']>0


def test_window_expiry_and_full_storage_leave_alarm_intact(client,station,monkeypatch):
    wid,url,current=_start(client,station)
    _replay(monkeypatch)
    assert worker.watch_once(wid)
    process(wid)
    _,_,root=_book(client,url,current,_first(client,url)['task_id'])
    assert client.get(root+'/0').status_code==200
    with Session(engine()) as db, db.begin():
        rec=db.scalars(select(onset.FireWindow).filter_by(workspace_id=wid)).one()
        rec.expires_at=now()-timedelta(seconds=1)
    assert client.get(root+'/0').status_code==404
    with Session(engine()) as db, db.begin():
        onset.expire(db,str(uuid4()))
        assert db.scalar(select(onset.FireWindow).filter_by(workspace_id=wid)).images
        onset.expire(db,wid)
    with Session(engine()) as db:
        assert db.scalar(select(onset.FireWindow).filter_by(workspace_id=wid)).images is None
    assert _ok(client.get(url+'/tasks'))['items']


def test_full_storage_never_blocks_alarm(client,station,monkeypatch):
    monkeypatch.setattr(onset,'WATCH_LIMIT',64)
    wid,url,current=_start(client,station)
    _replay(monkeypatch)
    assert worker.watch_once(wid)
    assert current()['window_full'] and current()['frame']['alarm']
    process(wid)
    assert _ok(client.get(url+'/alerts'))['total']==1


def test_reference_or_replay_cannot_feed_field_watch(client,station,monkeypatch):
    wid,url,current=_start(client,station)
    calls=[]
    monkeypatch.setattr(worker,'read_segment',lambda *args:calls.append(1))
    with Session(engine()) as db, db.begin():
        channel=db.scalars(select(MediaChannel).filter_by(workspace_id=wid)).one()
        channel.data={**channel.data,'replay':True}
    assert not current()['channels']
    with Session(engine()) as db, db.begin():
        channel=db.scalars(select(MediaChannel).filter_by(workspace_id=wid)).one()
        channel.data={**channel.data,'replay':False}
        gateway=db.get(MediaGateway,channel.gateway_id)
        gateway.data={**gateway.data,'specification':{'public_reference':True}}
    assert not current()['channels']
    worker.watch_once(wid)
    assert not calls and not _ok(client.get(url+'/alerts'))['items']
    with Session(engine()) as db:
        assert db.scalar(select(onset.FireWindow).filter_by(workspace_id=wid)) is None


def test_window_excludes_discontinuities_and_does_not_reuse_alarm():
    def sample(i,**fields):
        result=dict(alarm=False,view_stable=True,media_clock=dict(pts_us=i*1000000,ordinal=i))
        result.update(fields)
        return (start+timedelta(seconds=i),bytes([i])),result
    def step(i,**fields):
        item,result=sample(i,**fields)
        return history.steps([item],[result],0)
    start=now()
    history=onset.BeforeAlarm()
    for i in range(110):
        step(i)
    alarm,prior=step(110,alarm=True)
    assert len(prior)==8 and all(0<(alarm[0]-p[0]).total_seconds()<=60 for p in prior)
    assert step(111,alarm=True) is None
    for flag in (dict(signal_missing=True),dict(view_changed=True),dict(comparison_failed=True),
                 dict(view_stable=False),dict(visibility='limited'),dict(media_clock={}),
                 dict(media_clock=dict(pts_us=0,ordinal=1))):
        step(112)
        step(113,**flag)
        assert step(114,alarm=True) is None
    step(115)
    assert step(118,alarm=True) is None
    step(119)
    items,results=zip(sample(120,alarm=True),sample(121,comparison_failed=True))
    assert history.steps(items,results,0) is None and not history.history
