"""A user's next photograph must come from the active, authorized camera stream."""
from datetime import datetime, timedelta
from time import sleep

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.models import Audit, Observation, VideoReadReservation, now
from tests.test_fire_continuous_watch import picture, start
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok


def test_relocking_cannot_extend_the_deadline_or_hide_invalid_frames():
    from generic_agents import fire_stream_recheck as receipt
    t = now()
    data = receipt.begin(dict(continuous=True,fixed_area=True,area_bound=True),t)
    pose = dict(ready=True,aligning=True,lost=True)
    view = dict(segment='session',batch=1,area=dict(origin={'shape':[640,360]}),
                history=dict(batch=1,backdrop=pose))
    row = dict(visibility='detail',view_check='unconfirmed',alarm=False)
    assert receipt.aligning(data,view,[row])
    for change in (dict(area_hold='reset'),dict(requested=True),dict(fixed_area=False),
                   dict(area_bound=False),dict(continuous=False)):
        assert not receipt.aligning(dict(data,**change),view,[row])
    for change in (dict(alarm=True),dict(view_changed=True),dict(view_check='transition'),
                   dict(signal_missing=True),dict(comparison_failed=True),dict(visibility='limited'),
                   dict(observation_issue='stale'),dict(observation_issue='frozen'),
                   dict(observation_issue='auxiliary_unavailable')):
        assert not receipt.aligning(data,view,[row,dict(row,**change)])
    assert not receipt.aligning(data,dict(view,batch=2),[row])
    assert not receipt.aligning(data,dict(view,area={}),[row])
    ready = dict(visibility='detail',view_stable=True,alarm=False)
    assert not receipt.aligning(data,view,[row,ready])
    view['history'] = dict(batch=1,backdrop=dict(ready=True,lost=False),stable_tail='last')
    assert receipt.aligning(data,view,[row,ready])
    assert not receipt.aligning(data,view,[ready,row])
    assert not receipt.aligning(data,view,[row,ready,row])
    assert not receipt.aligning(data,view,[row])
    assert receipt.status(data,t+timedelta(seconds=59))['state']=='pending'
    assert receipt.status(data,t+timedelta(minutes=1))['state']=='failed'
    assert receipt.status(data,t,lost=True)['state']=='failed'


def _reader(monkeypatch,stream,*,interrupt=False):
    # Exercise normal ranking, commits, deduplication, evidence access and alert dispatch.
    # Only the camera transport and the score at each input are controlled.
    alarms = {picture(color)[0][1] for color in ('red','orange')}

    def infer(batch,*args):
        results = []
        for _,image in batch:
            hot = image in alarms
            results.append(dict(smoke_probability=.84 if hot else .06,secondary_score=.76 if hot else .02,
                                alarm=hot,follow_up=hot,visibility='detail',reason='监测画面',
                                category='alert' if hot else 'insufficient',
                                box=[.2,.2,.3,.3] if hot else None,
                                follow_up_box=[.2,.2,.3,.3] if hot else None))
        return results

    def unexpected(p,identity,lease,stage,exc):
        raise exc

    monkeypatch.setattr(video,'read_segment',stream)
    monkeypatch.setattr(video,'infer',infer)
    if not interrupt:
        monkeypatch.setattr(video,'_blocked',unexpected)


def _active_read(wid):
    with Session(engine()) as db:
        watch, = db.scalars(select(Watch).filter_by(workspace_id=wid))
        return watch.data['lease'],watch.due,watch.data['receipt']


def _queue(client,station):
    wid,url,current,change,_ = station
    before = current()
    assert before['streaming'] and not before['requested']
    active = _active_read(wid)
    assert all(active)
    request = {k:before[k] for k in ('grant_id','grant_version','version')}
    _ok(change('check'))
    after = current()
    # The reader still owns the same watch version and alarm continuity.
    assert after['version']==before['version'] and after['streaming']
    assert after['requested'] and after['recheck']['state']=='pending'
    assert not after['recheck'].get('signal')
    assert client.put(url+'/video-watch',json=dict(request,action='check')).status_code==409
    assert _active_read(wid)==active and current()['version']==after['version']
    assert not video.watch_once(wid)
    sleep(.01)
    return active


def _preview(url,row):
    return url+'/video-watch/'+row['grant_id']+'/frame/'+row['recheck']['signal']


def _ready(client,url,current,selected,alarm):
    row = current()
    assert not row['requested']
    card = row['recheck']
    assert card['state']=='ready' and card['alarm'] is alarm
    assert datetime.fromisoformat(card['at'])==selected[0]
    image = _preview(url,row)
    response = client.get(image)
    assert response.status_code==200 and response.content==selected[1]
    assert 'no-store' in response.headers['cache-control']
    assert current.staff.get(image).status_code==403
    return image


@pytest.mark.parametrize('mixed',[False,True])
def test_pending_survives_buffered_batch_and_photo_survives_later_alarm(client,station,monkeypatch,mixed):
    wid,current,change = start(client,station)
    url = station[1]
    selected = []

    def stream(gw,ch,end,validate,submit):
        submit(picture('green'))
        buffered = picture('yellow')
        sleep(.01)
        ticket = _queue(client,station)
        # Even a mixed batch began before the request. Never substitute it for a new capture.
        submit(buffered+(picture('black') if mixed else []))
        assert current()['requested'] and current()['recheck']['state']=='pending'
        assert _active_read(wid)==ticket
        selected.extend(picture('blue')[0])
        submit([tuple(selected)])
        image = _ready(client,url,current,selected,False)
        assert _active_read(wid)==ticket and 0<current()['recheck_wait_ms']<=10000
        rejected = change('check')
        assert rejected.status_code==409 and rejected.json()['detail']=='复查间隔未到，请稍候。'
        assert not current()['requested']
        submit(picture('red'))
        later = current()
        assert later['frame']['alarm'] and later['frame']['signal']!=later['recheck']['signal']
        assert client.get(image).content==selected[1]
        validate()

    _reader(monkeypatch,stream)
    assert video.watch_once(wid)
    engine().dispose()
    image = _ready(client,url,current,selected,False)
    assert not current()['streaming'] and not current()['issue']
    with Session(engine()) as db:
        ticket, = db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid))
        frames = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame')).all()
        assert len(frames)==2 and {r.data['receipt'] for r in frames}=={ticket.id}
        assert {r.data['segment_batch'] for r in frames}=={3,4}
        assert db.get(Observation,current()['recheck']['signal']).observed_at==selected[0]
    # A tampered association must not open another retained photograph.
    with Session(engine()) as db, db.begin():
        receipt, = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.rechecked'))
        receipt.data = {**receipt.data, 'marker':'unrelated'}
    assert client.get(image).status_code==404
    assert current()['frame']['alarm']
    process(wid)
    process(wid)
    assert _ok(client.get(url+'/alerts'))['total']==1
    _ok(change('stop'))
    engine().dispose()
    assert not current().get('recheck') and client.get(image).status_code==404
    inactive = current()
    channel = inactive['channels'][0]
    body = {k:inactive[k] for k in ('grant_id','grant_version','version')}
    _ok(client.put(url+'/video-watch',json=dict(body,action='start',continuous=True,
         channel_id=channel['id'],monitoring_consent=channel['continuous_consent'])))
    assert current()['streaming'] is False and not current().get('recheck')
    assert client.get(image).status_code==404


def test_new_alarm_wins_request_without_double_delivery(client,station,monkeypatch):
    wid,current,_ = start(client,station)
    url = station[1]
    selected = []

    def stream(gw,ch,end,validate,submit):
        submit(picture('white'))
        _queue(client,station)
        batch = picture('green')+picture('red')+picture('blue')
        selected.extend(batch[1])
        submit(batch)
        _ready(client,url,current,selected,True)
        assert current()['frame']['signal']==current()['recheck']['signal']
        process(wid)
        assert _ok(client.get(url+'/alerts'))['total']==1
        # Compare two mixed batches. An all-alarm batch starts a separate plume track.
        submit(picture('orange')+picture('black'))

    _reader(monkeypatch,stream)
    assert video.watch_once(wid)
    engine().dispose()
    _ready(client,url,current,selected,True)
    assert _ok(client.get(url+'/alerts'))['total']==1
    with Session(engine()) as db:
        alarm, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
        assert alarm.signal_id==current()['recheck']['signal']
        assert len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())==1


def test_request_does_not_split_an_existing_alarm_track(client,station,monkeypatch):
    wid,current,_ = start(client,station)
    url = station[1]

    def stream(gw,ch,end,validate,submit):
        submit(picture('red'))
        process(wid)
        assert _ok(client.get(url+'/alerts'))['total']==1
        _queue(client,station)
        submit(picture('orange'))
        after = current()
        assert not after['requested'] and after['latest']['alarm']
        assert after['recheck']['state'] in ('failed','ready')
        if after['recheck']['state']=='ready':
            assert after['recheck']['alarm']

    _reader(monkeypatch,stream)
    assert video.watch_once(wid)
    with Session(engine()) as db:
        count = len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())
    if count>1:
        process(wid)
    engine().dispose()
    assert _ok(client.get(url+'/alerts'))['total']==1
    with Session(engine()) as db:
        assert len(db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all())==1


def test_alarm_from_buffer_still_dispatches_without_consuming_request(client,station,monkeypatch):
    wid,current,_ = start(client,station)
    url = station[1]

    def stream(gw,ch,end,validate,submit):
        submit(picture('green'))
        earlier = picture('red')
        sleep(.01)
        _queue(client,station)
        submit(earlier)
        assert current()['requested'] and current()['recheck']['state']=='pending'
        process(wid)
        assert _ok(client.get(url+'/alerts'))['total']==1
        new = picture('blue')
        submit(new)
        _ready(client,url,current,new[0],False)

    _reader(monkeypatch,stream)
    assert video.watch_once(wid)
    process(wid)
    assert _ok(client.get(url+'/alerts'))['total']==1


@pytest.mark.parametrize('stop',[False,True])
def test_interruption_or_stop_does_not_replay_request_on_another_read(client,station,monkeypatch,stop):
    wid,current,change = start(client,station)
    progress = []

    def interrupt(gw,ch,end,validate,submit):
        submit(picture('green'))
        _queue(client,station)
        if stop:
            _ok(change('stop'))
            progress.append('stopped')
            submit(picture('red'))
        else:
            progress.append('disconnected')
            raise EOFError('stream interrupted')

    _reader(monkeypatch,interrupt,interrupt=True)
    assert video.watch_once(wid)
    engine().dispose()
    assert progress==['stopped' if stop else 'disconnected']
    after = current()
    assert not after['streaming'] and not after['requested']
    if stop:
        assert not after['active'] and not after.get('recheck')
        assert not video.watch_once(wid)
    else:
        assert after['issue'] and after['recheck']['state']=='failed'
        assert not after['recheck'].get('signal')
        with Session(engine()) as db,db.begin():
            watch, = db.scalars(select(Watch).filter_by(workspace_id=wid))
            watch.due = now()-timedelta(seconds=1)
        def resume(gw,ch,end,validate,submit):
            submit(picture('blue'))
        _reader(monkeypatch,resume)
        assert video.watch_once(wid)
        assert not current()['issue'] and not current()['requested']
        assert (current().get('recheck') or {}).get('state') not in ('ready','pending')
    with Session(engine()) as db:
        assert not db.scalar(select(Observation).filter_by(workspace_id=wid))


def test_stale_request_never_promotes_unrelated_automatic_image(client,station,monkeypatch):
    wid,current,_ = start(client,station)

    def stream(gw,ch,end,validate,submit):
        submit(picture('white'))
        _queue(client,station)
        with Session(engine()) as db, db.begin():
            row = db.scalar(select(Watch).filter_by(workspace_id=wid))
            old = (now()-timedelta(seconds=61)).isoformat()
            row.data = {**row.data, 'checked':old, 'recheck':dict(at=old,state='pending')}
        assert current()['recheck']['state']=='failed' and not current()['requested']
        submit(picture('green'))
        assert current()['recheck']['state']=='failed'
        assert not current()['frame']
        _queue(client,station)
        batch = picture('blue')
        submit(batch)
        _ready(client,station[1],current,batch[0],False)

    _reader(monkeypatch,stream)
    assert video.watch_once(wid)
    with Session(engine()) as db:
        assert len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())==1

@pytest.mark.parametrize('failure',['low_detail','lost_receipt','low_detail_alarm'])
def test_unusable_result_or_failed_receipt_never_hides_an_alarm(client,station,monkeypatch,failure):
    from sqlalchemy import text
    from generic_agents import fire_stream_recheck
    wid,current,_ = start(client,station)
    alarm = failure!='low_detail'
    entered = []

    def stream(gw,ch,end,validate,submit):
        _queue(client,station)
        submit(picture('red' if alarm else 'green'))
        status = current()
        assert status['recheck']['state']=='failed' and not status['requested']
        assert status['latest']['alarm'] is alarm
        if not alarm:
            assert '无法判断' in status['recheck']['reason'] and not status['frame']
        if failure=='lost_receipt':
            assert entered==[True] and '未保存' in status['recheck']['reason']

    _reader(monkeypatch,stream)
    if failure=='lost_receipt':
        def broken(db,*args):
            entered.append(True)
            db.execute(text('SELECT 1/0'))  # Real statement failure inside the optional savepoint.
        monkeypatch.setattr(fire_stream_recheck,'audit',broken)
    else:
        scores = video.infer
        def low_detail(*args):
            return [dict(r, observation_issue='low_detail') for r in scores(*args)]
        monkeypatch.setattr(video,'infer',low_detail)
    assert video.watch_once(wid)
    if alarm:
        process(wid)
    engine().dispose()
    assert not current()['issue']
    assert _ok(client.get(station[1]+'/alerts'))['total']==int(alarm)
    with Session(engine()) as db:
        assert not db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.video.rechecked'))
        assert len(db.scalars(select(Observation).filter_by(workspace_id=wid)).all())==int(alarm)
