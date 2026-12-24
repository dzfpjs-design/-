"""Loss of a fixed view does not erase a fire alarm or prove a clear scene."""
from datetime import timedelta
from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_fusion import combine
from generic_agents.fire_review import FireFrame
from generic_agents.fire_signal import update
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, now
from tests.test_industry_observation import _ingest
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok


def picture(shade):
    photo = BytesIO()
    Image.new('RGB', (120, 90), (0, shade, 0)).save(photo, 'JPEG')
    return photo.getvalue()


def locate(client, path):
    task = _ok(client.get(path))
    _ok(client.post(path + '/place', json=dict(version=task['version'], revision=0,
        request_id=str(uuid4()), latitude=24.009, longitude=117., reason='现场定位')))


def quiet(**flags):
    return dict(smoke_probability=.02, secondary_score=.03, alarm=False, follow_up=False,
                category='insufficient', reason='未达告警线', visibility='detail', **flags)


@pytest.mark.parametrize('bad_first', [True,False])
def test_glare_belongs_to_one_frame_not_the_entire_poll(client, station, monkeypatch, bad_first):
    wid, url, current, _, _ = station
    alarm = dict(worker.infer()[0],visibility='detail')
    results = [alarm,quiet()]
    results[0 if bad_first else 1].update(visibility='limited',exposure_issue='glare')
    monkeypatch.setattr(worker,'capture',lambda *a:[(now(),picture(n)) for n in (37,79)])
    monkeypatch.setattr(worker,'infer',lambda *a:results)
    assert worker.watch_once(wid)
    process(wid)
    engine().dispose()
    row = current()
    latest = row['latest']
    assert latest['alarm'] and latest['visibility']=='partial'
    assert latest.get('selected_picture_issue')==('glare' if bad_first else None)
    assert latest['last_picture_issue']==(None if bad_first else 'glare')
    signal = latest['signal']
    with Session(engine()) as db:
        alarm = db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid, signal_id=signal))
        assert alarm
        frame = db.scalar(select(FireFrame).filter_by(workspace_id=wid, signal=signal))
        assert frame and frame.data.get('picture_issue')==latest.get('selected_picture_issue')
    assert client.get(url+'/video-watch/'+row['grant_id']+'/frame/'+signal).content==picture(37)

    def feed():
        return next(v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera')

    actual = feed()
    if bad_first:
        assert actual['state']=='picture_review' and 'picture_issue' not in actual
    else:
        assert actual['state']=='picture_limited' and '强光' in actual['picture_issue']
        # An expired warning does not restore the older, clear observation.
        monkeypatch.setattr('generic_agents.industry_operations.now',lambda:now()+timedelta(seconds=62))
        assert feed()['state']=='missing' and 'picture_issue' not in feed()


@pytest.mark.parametrize('alarm_affected', [False, True])
def test_evidence_tracks_the_published_photo_not_the_batch(client, station, monkeypatch, alarm_affected):
    wid, url, current, _, _ = station
    alarm = dict(worker.infer()[0], visibility='detail', view_changed=alarm_affected)
    monkeypatch.setattr(worker, 'capture', lambda *a: [(now(),picture(v)) for v in (80,145)])
    monkeypatch.setattr(worker, 'infer', lambda *a: [alarm, quiet(view_changed=not alarm_affected)])
    assert worker.watch_once(wid)
    row = current()
    latest, signal = row['latest'], row['frame']['signal']
    assert latest['view_changed'] and latest['last_view_changed'] == (not alarm_affected)
    assert latest['alarm'] and latest['signal'] == signal and 'signal_status' not in latest
    process(wid)
    engine().dispose()
    with Session(engine()) as db:
        log = db.scalar(select(Audit).filter_by(workspace_id=wid, object_id=signal,
                                               action='industry.video.frame'))
        assert bool(log.data.get('view_changed')) == alarm_affected
        candidate = db.scalar(select(FireFrame.id).filter_by(workspace_id=wid, signal=signal))
        assert (candidate is None) == alarm_affected
        task_id = db.scalar(select(IndustryAlarm.task_id).filter_by(workspace_id=wid,signal_id=signal))
    path = url + '/tasks/' + task_id
    locate(client,path)
    evidence = _ok(client.get(path))['incident_evidence']
    frame, = [s for s in evidence['items'] if s.get('frame') == signal]
    camera, = [i for i in _ok(client.get(url+'/operations'))['feeds'] if i['source']=='camera']
    assert camera['state']=='view_changed'
    assert frame['origin'] and frame['triggered'] and frame['verdict'] == 'alarm'
    if alarm_affected:
        assert '调看其他机位' in evidence['location_notice']
        assert frame['use']=='需补充观测' and frame['coverage']=='unknown'
        assert frame['basis']=='原监测背景无法确认，请调看其他机位。'
        assert '摄像头' not in evidence['fusion']['sources']
    else:
        assert frame['coverage']=='inside' and '摄像头' in evidence['fusion']['sources']


@pytest.mark.parametrize('sensor_first', [False, True])
@pytest.mark.parametrize('flags',[dict(view_changed=True),dict(view_check='transition'),
                                  dict(comparison_failed=True),dict(view_check='unconfirmed')])
def test_shifted_camera_and_sensor_cannot_absorb_one_another(client, station, monkeypatch, sensor_first,flags):
    wid, url, current, _, sensor = station
    alarm = dict(worker.infer()[0], **flags, visibility='detail')
    monkeypatch.setattr(worker, 'infer', lambda *a: [alarm])

    def notify_sensor():
        identity = _ingest(client, sensor, {'smoke_concentration':87})
        process_workspace(wid)
        return identity

    if sensor_first:
        other = notify_sensor()
    assert worker.watch_once(wid)
    identity = current()['frame']['signal']
    process(wid)
    if not sensor_first:
        other = notify_sensor()
    engine().dispose()
    with Session(engine()) as db:
        tasks = {v.signal_id: v.task_id for v in db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))}
    assert tasks[identity] != tasks[other]
    assert '单独核查' in _ok(client.get(url+'/tasks/'+tasks[identity]))['title']


def test_rechecking_a_shifted_camera_cannot_label_a_different_scene(client, station, monkeypatch):
    wid, url, current, change, _ = station
    assert worker.watch_once(wid)
    process(wid)
    task, = _ok(client.get(url+'/tasks'))['items']
    locate(client,url+'/tasks/'+task['id'])
    _ok(change('check'))
    monkeypatch.setattr(worker,'capture',lambda *a:[(now(),picture(60))])
    monkeypatch.setattr(worker,'infer',lambda *a:[quiet(view_changed=True)])
    assert worker.watch_once(wid)
    identity = current()['latest']['signal']
    process(wid)
    engine().dispose()
    with Session(engine()) as db:
        assert db.scalar(select(FireFrame.id).filter_by(workspace_id=wid,signal=identity)) is None
    assert client.get(url+'/video-watch/'+current()['grant_id']+'/frame/'+identity).content == picture(60)


@pytest.mark.parametrize('flags,state', [
    (dict(view_changed=True), 'view_changed'),
    (dict(view_check='transition'), 'view_unverified'),
    (dict(view_check='unconfirmed'), 'view_unverified'),
    (dict(comparison_failed=True), 'view_unverified'),
])
def test_supplement_retries_until_a_usable_frame(client, station, monkeypatch, flags, state):
    wid, url, current, _, sensor = station
    _ingest(client,sensor,{'smoke_concentration':87})
    process_workspace(wid)
    task, = _ok(client.get(url+'/tasks'))['items']
    locate(client, url+'/tasks/'+task['id'])
    monkeypatch.setattr(worker,'infer',lambda *a: [quiet(**flags)])
    assert worker.watch_once(wid)
    engine().dispose()
    assert not current()['supplement']
    assert bool(current()['latest'].get('last_view_changed')) == (state=='view_changed')
    assert next(v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera')['state']==state
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        assert not watch.data.get('covered') and not watch.data.get('signal_outage')
        key, = watch.data['supplement_wait']
        watch.data = {**watch.data, 'supplement_wait': {key:(now()-timedelta(seconds=1)).isoformat()}}
    engine().dispose()
    monkeypatch.setattr(worker,'infer',lambda *a: [quiet()])
    assert worker.watch_once(wid)
    assert 'view_changed' not in current()['latest'] and current()['supplement']['task_id']==task['id']
    process(wid)
    assert next(v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera')['state']=='current'
    with Session(engine()) as db:
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        assert watch.data['covered']==[key] and not watch.data.get('supplement_wait')


@pytest.mark.parametrize('view,quality,issue',[
    ('transition',{},'unconfirmed'),
    ('unconfirmed',{},'unconfirmed'),
    ('checking',{},'unconfirmed'),
    ('transition',{'visibility':'limited'},'limited'),
    ('transition',{'visibility':'limited','lower_detail_only':True},'lower'),
    ('failed',{'visibility':'unknown'},'unknown'),
])
def test_transition_alarm_reaches_duty_without_lending_location_or_training(client, station, monkeypatch,
                                                                          view,quality,issue):
    wid, url, current, _, _ = station
    alarm = dict(worker.infer()[0], visibility='detail')
    alarm.update(quality)
    alarm.update({'comparison_failed':True} if view=='failed' else {'view_check':view})
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        watch.data = dict(watch.data, referral_view='earlier')
        if view=='checking':
            watch.data = dict(watch.data,latest={'view_check':'unconfirmed'})
    monkeypatch.setattr(worker,'infer',lambda *a:[alarm])
    assert worker.watch_once(wid)
    latest = current()['latest']
    expected = 'unconfirmed' if view=='checking' else view
    assert latest['alarm'] and latest['view_check']==expected and not latest.get('view_changed')
    signal = latest['signal']
    process(wid)
    engine().dispose()
    with Session(engine()) as db:
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        assert not watch.data.get('referral_view')
        log = db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=signal,action='industry.video.frame'))
        assert log.data.get('view_unverified') and not log.data.get('referral_view')
        assert log.data['picture_issue']==issue
        assert db.scalar(select(FireFrame.id).filter_by(workspace_id=wid,signal=signal)) is None
        task = db.scalar(select(IndustryAlarm.task_id).filter_by(workspace_id=wid,signal_id=signal))
    path = url+'/tasks/'+task
    locate(client,path)
    evidence = _ok(client.get(path))['incident_evidence']
    frame, = [s for s in evidence['items'] if s.get('frame')==signal]
    assert frame['triggered'] and frame['use']=='需补充观测'
    assert '摄像头' not in evidence['fusion']['sources']


@pytest.mark.parametrize('problem', [dict(view_changed=True),dict(view_check='transition'),
                                     dict(comparison_failed=True),dict(view_check='unconfirmed')])
def test_alarm_restarts_on_view_loss_and_recovery_without_flooding(station, monkeypatch, problem):
    wid, _, current, _, _ = station
    alarm = dict(worker.infer()[0], category='alert', follow_up_box=[.1,.1,.2,.2])

    def capture(shade, changed):
        with Session(engine()) as db, db.begin():
            watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
            watch.due = now()
        monkeypatch.setattr(worker, 'capture', lambda *a: [(now(), picture(shade))])
        flags = problem if changed else {'view_stable': True}
        monkeypatch.setattr(worker, 'infer', lambda *a: [dict(alarm, visibility='detail', **flags)])
        assert worker.watch_once(wid)
        return current()['latest']

    assert capture(10, False)['signal']
    assert capture(50, True)['signal']
    with Session(engine()) as db:
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        assert not any(watch.data.get(k) for k in ('alarm_peers','referral_view','plume'))
    repeated = capture(100, True)
    assert repeated['alarm'] and 'signal' not in repeated and 'signal_status' not in repeated
    # A quiet return and another departure in one read break the old reminder.
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        watch.due = now()
    monkeypatch.setattr(worker,'capture',lambda *a:[(now(),picture(v)) for v in (110,120)])
    monkeypatch.setattr(worker,'infer',lambda *a:[quiet(view_stable=True),dict(alarm,**problem)])
    assert worker.watch_once(wid) and current()['latest']['signal']
    assert capture(150, False)['signal']


def test_obscured_alarm_is_not_an_independent_vote_or_clearance():
    sensor = dict(source='sensor', verdict='alarm')
    camera = dict(source='camera', verdict='alarm', coverage='inside', view_changed=True)
    assert combine([sensor,camera], [], None, has_location=True)['sources']==['烟雾传感器']
    pending = dict(camera,view_changed=False,view_unverified=True)
    assert combine([sensor,pending],[],None,has_location=True)['sources']==['烟雾传感器']
    field = [dict(findings=dict(field='clear'))]
    blocked = combine([camera],field,None,has_location=True)
    assert not blocked['sources'] and blocked['conflict']
    assert any('原监测背景' in line for line in blocked['reasons'])
    assert '多类' in combine([sensor,camera,dict(camera,view_changed=False)],[],None,has_location=True)['title']


def test_ongoing_view_change_does_not_confirm_signal_recovery():
    start = now()
    data = {}
    def report(second, **flags):
        return update(data, [(start+timedelta(seconds=second), picture(20*second))], [quiet(**flags)])
    assert report(1,signal_missing=True)[0][0]=='lost'
    assert not report(2) and not report(5,view_changed=True)
    assert not report(6) and report(9)[0][0]=='restored'
    assert not data.get('signal_outage')


def test_pending_after_a_pan_survives_a_new_batch_and_watch_restart(client, station, monkeypatch):
    wid, url, current, change, _ = station
    alarm = dict(worker.infer()[0], visibility='detail')

    def capture(shade, result):
        with Session(engine()) as db, db.begin():
            watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
            watch.due = now()
        monkeypatch.setattr(worker, 'capture', lambda *a: [(now(), picture(shade))])
        monkeypatch.setattr(worker, 'infer', lambda *a: [result])
        assert worker.watch_once(wid)
        engine().dispose()
        return current()['latest']

    def feed():
        return next(v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera')['state']

    assert capture(60,quiet(view_changed=True))['last_view_changed']
    latest = capture(125,dict(alarm,view_check='checking'))
    assert latest['alarm'] and latest.get('view_check')=='unconfirmed'
    process(wid)
    signal = latest['signal']
    with Session(engine()) as db:
        meta = db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=signal,
                                                action='industry.video.frame'))
        assert meta.data['view_unverified'] and not meta.data.get('alarm_areas')
        assert db.scalar(select(FireFrame.id).filter_by(workspace_id=wid,signal=signal)) is None
        assert db.scalar(select(IndustryAlarm.task_id).filter_by(workspace_id=wid,signal_id=signal))
    assert feed()=='view_unverified'
    _ok(change('stop'))
    engine().dispose()
    assert feed()=='view_unverified'
    _ok(change('start'))
    assert feed()=='view_unverified'
    latest = capture(180,dict(alarm,view_stable=True))
    assert latest.get('signal')!=signal and not latest.get('view_check')
    process(wid)
    assert feed()=='current'
