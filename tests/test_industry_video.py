"""Exercise the durable video workflow with a controlled decoder and scores."""
from datetime import timedelta
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents import industry_video as video, industry_video_worker as worker
from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_worker import process_workspace
from generic_agents.models import MediaGateway, MediaChannel, VideoReadReservation, Observation, now
from generic_agents.worker import process_once
from tests.test_forest_agent_journeys import _publish
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _operator
from tests.test_industry_multisource import _camera
from tests.test_industry_observation import _sources, _ingest
from tests.test_setup_trial import _ok


def sample(*args):
    buf = BytesIO()
    Image.new('RGB', (120, 90), 'green').save(buf, 'JPEG')
    return [(now(),buf.getvalue())]


@pytest.fixture()
def station(client, account, monkeypatch):
    monkeypatch.setattr(video,'models',lambda:['a'*64,'b'*64])
    monkeypatch.setattr(worker,'models',video.models)
    monkeypatch.setattr(worker,'capture',sample)
    monkeypatch.setattr(worker,'infer',lambda *a:[dict(smoke_probability=.81,secondary_score=.9,
        alarm=True,follow_up=True,category='broad',reason='云雾干扰待核实')])
    yield from _station(client, account)


def _station(client, account, *, fixed_view=None):
    with TestClient(app) as staff:
        operator, _, _ = _operator(staff, account[2])
        release = _publish(client, operator)
        p, grants, sensor, _ = _sources(client, release)
        camera = _camera(client, sensor)
        camera['camera_view'] = fixed_view or dict(longitude=117., latitude=24., heading=0., hfov=120.,
                                     range_m=2000., obstruction='clear')
        _ok(client.put(grants,json=sensor))
        _ok(client.put(grants,json=camera))
        url = URL+'/'+release['id']
        endpoint = url+'/video-watch'
        assert staff.get(endpoint).status_code == 403
        with Session(engine()) as db, db.begin():
            gateway = MediaGateway(workspace_id=p.workspace_id,status='ready',data={
                'generation':1, 'name':'东站', 'rtsp_origin':'rtsp://127.0.0.1:8554'})
            db.add(gateway)
            db.flush()
            db.add(MediaChannel(workspace_id=p.workspace_id,gateway_id=gateway.id,path='hill',
                data={'name':'北坡','read_authorized':True,'generation':1}))

        def current():
            return _ok(client.get(endpoint))['rows'][0]

        current.staff = staff

        def change(action):
            row=current()
            command={k:row[k] for k in ('version','grant_id','grant_version')}
            if action=='start':
                command['channel_id']=row['channels'][0]['id']
                assert client.put(endpoint,json=dict(command,action=action)).status_code==409
                command['monitoring_consent']=row['channels'][0]['monitoring_consent']
            return client.put(endpoint,json=dict(command, action=action))

        _ok(change('start'))
        assert change('start').status_code==409
        yield p.workspace_id, url, current, change, sensor


def process(wid):
    assert process_once(workspace_id=wid,kinds=['process_observation'],deliver=False)
    process_workspace(wid)


def test_gate_image_duplicate_and_stop(client,station):
    wid,url,current,change,_ = station
    assert worker.watch_once(wid)
    row=current()
    assert row['latest']['alarm'] and row['frame']
    process(wid)
    assert not worker.watch_once(wid)
    signal=row['frame']['signal']
    photo=url+'/video-watch/'+row['grant_id']+'/frame/'+signal
    assert client.get(photo).content==sample()[0][1]
    task=_ok(client.get(url+'/tasks'))['items'][0]
    detail=_ok(client.get(url+'/tasks/'+task['id']))
    assert [x['frame'] for x in detail['incident_evidence']['items'] if x.get('origin')]==[signal]
    assert any(x.get('assessment')=='云雾干扰待核实' for x in detail['incident_evidence']['items'])
    _ok(change('check'))
    assert worker.watch_once(wid) and current()['latest']['duplicate']
    with Session(engine()) as db:
        for model,total in [(IndustryAlarm,1),(Observation,1),(VideoReadReservation,2)]:
            assert db.scalar(select(func.count()).select_from(model).filter_by(workspace_id=wid))==total
    _ok(change('stop'))
    assert client.get(photo).status_code == 404 and not worker.watch_once(wid)


def test_visibility_survives_reload_and_clears_after_recovery(client,station,monkeypatch):
    wid,url,current,change,_=station
    def check(state):
        monkeypatch.setattr(worker,'infer',lambda *args:[dict(smoke_probability=.02,secondary_score=.03,
            alarm=False,follow_up=False,category='insufficient',reason='无明显烟羽',visibility=state)])
        assert worker.watch_once(wid)
        with Session(engine()) as db:
            row=db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
            assert row.data['latest'].get('visibility')==current()['latest'].get('visibility')
            assert not row.data['latest']['alarm']
    check('limited')
    assert current()['latest']['visibility']=='limited'
    _ok(change('check'))
    check('detail')
    assert 'visibility' not in current()['latest']


def test_camera_outage_recheck_and_restore(station, monkeypatch):
    wid, _, current, change, _ = station
    first = now()
    def read(t, body, **extra):
        result = dict(smoke_probability=.02, secondary_score=.03, alarm=False, follow_up=False,
                      category='insufficient', reason='无明显烟羽', visibility='detail')
        result.update(extra)
        image = BytesIO()
        Image.new('RGB', (120, 90), (0, body[0]*3, 0)).save(image,'JPEG')
        monkeypatch.setattr(worker, 'capture', lambda *a: [(first+timedelta(seconds=t), image.getvalue())])
        monkeypatch.setattr(worker, 'infer', lambda *a: [result])
        if t == 3:
            _ok(change('check'))
        elif t:
            with Session(engine()) as db, db.begin():
                watch = db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
                watch.due = now()
        assert worker.watch_once(wid)
        engine().dispose()
        return current()['latest']

    for t in (0, 3):
        lost = read(t, b'card', signal_missing=True, visibility='limited', follow_up=True)
        assert lost['signal_status'] == 'missing' and lost['signal_since'] == first.isoformat()
        assert not current()['frame']
    with Session(engine()) as db:
        assert not db.scalar(select(Observation).filter_by(workspace_id=wid))
    for t, body, issue in ((6,b'A',None),(9,b'A',None),(12,b'B','frozen'),(15,b'C',None)):
        assert read(t, body, observation_issue=issue)['signal_status'] == 'returning'
    assert 'signal_status' not in read(18, b'D')
    with Session(engine()) as db:
        actions = db.scalars(select(worker.Audit.action).filter_by(workspace_id=wid)
                             .where(worker.Audit.action.like('industry.video.signal.%'))).all()
        assert sorted(actions) == ['industry.video.signal.lost','industry.video.signal.restored']


def test_camera_signal_alarm_preserved(station, monkeypatch):
    wid, _, current, _, _ = station
    warning = worker.infer()[0]
    monkeypatch.setattr(worker,'infer',lambda *a:[dict(warning,signal_missing=True,visibility='limited')])
    assert worker.watch_once(wid)
    row = current()
    assert row['latest']['signal_status'] == 'missing' and row['latest']['alarm']
    assert row['frame']['signal']
    process(wid)
    with Session(engine()) as db:
        assert db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid))
    def next_batch(color, result):
        def frame(*args):
            jpeg = BytesIO()
            Image.new('RGB', (120,90), color).save(jpeg,'JPEG')
            return [(now(),jpeg.getvalue())]
        with Session(engine()) as db, db.begin():
            db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid)).due = now()
        monkeypatch.setattr(worker, 'capture', frame)
        monkeypatch.setattr(worker, 'infer', lambda *args:[result])
        assert worker.watch_once(wid)
        return current()
    repeat = next_batch('red',dict(warning,signal_missing=True,visibility='limited'))
    assert repeat['latest']['alarm'] and 'signal' not in repeat['latest']
    assert repeat['frame']['signal'] == row['frame']['signal']
    restored = next_batch('blue',dict(warning,visibility='detail'))
    assert restored['latest']['signal'] != row['frame']['signal']


def test_mixed_capture_saves_real_alarm_and_restarts_after_gap(station, monkeypatch):
    wid, _, current, _, _ = station
    alarm = dict(worker.infer()[0], visibility='detail')
    card = dict(alarm, signal_missing=True, visibility='limited', smoke_probability=.98)
    def submit(times, results):
        def capture(*args):
            frames = []
            for i in times:
                jpeg = BytesIO()
                Image.new('RGB', (120,90), (i*21, 230, 41)).save(jpeg,'JPEG')
                frames.append((now(),jpeg.getvalue()))
            return frames
        monkeypatch.setattr(worker, 'capture', capture)
        monkeypatch.setattr(worker, 'infer', lambda *args: results)
        with Session(engine()) as db, db.begin():
            db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid)).due = now()
        assert worker.watch_once(wid)
        latest = current()['latest']
        assert latest['score'] == .81
        return latest['signal']
    first = submit([1,2], [alarm,card])
    assert current()['latest']['signal_status'] == 'missing'
    second = submit([4], [alarm])
    third = submit([6,7], [card,alarm])
    assert len({first,second,third}) == 3


def test_no_write_after_midflight_revoke(client,station,monkeypatch):
    wid,url,current,change,_=station
    def stop(*args):
        _ok(change('stop'))
        return sample()
    monkeypatch.setattr(worker,'capture',stop)
    assert worker.watch_once(wid) and not current()['active']
    with Session(engine()) as db:
        assert not db.scalar(select(Observation.id).filter_by(workspace_id=wid))


def test_camera_retry_lease_and_supplement(client,station,monkeypatch):
    wid,url,current,change,sensor=station
    monkeypatch.setattr(worker,'capture',lambda *args: (_ for _ in ()).throw(TimeoutError()))
    assert worker.watch_once(wid) and current()['issue']
    assert not worker.watch_once(wid)
    monkeypatch.setattr(worker,'capture',sample)
    _ok(change('check'))
    assert worker._claim(wid)
    assert not worker._claim(wid)
    with Session(engine()) as db, db.begin():
        row=db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
        row.due=now()-timedelta(seconds=1)
    monkeypatch.setattr(worker,'infer',lambda *args:[dict(smoke_probability=.02, secondary_score=.03,
        alarm=False,follow_up=False,category='insufficient',reason='未达告警线')])
    assert worker.watch_once(wid) and not current()['issue']
    process(wid)
    _ingest(client,sensor,{'smoke_concentration':87})
    process_workspace(wid)
    task=_ok(client.get(url+'/tasks'))['items'][0]
    from uuid import uuid4
    def locate(lat, revision):
        path=url+'/tasks/'+task['id']
        _ok(client.post(path+'/place',json=dict(version=_ok(client.get(path))['version'],revision=revision,
            request_id=str(uuid4()),latitude=lat,longitude=117.,reason='巡护点定位')))
    locate(23.991,0)
    assert not worker.watch_once(wid)
    locate(24.009,1)
    assert worker.watch_once(wid)
    assert current()['supplement']['duplicate']
    assert not worker.watch_once(wid)
    with Session(engine()) as db, db.begin():
        row=db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
        assert not row.data.get('covered')
        key, = row.data['supplement_wait']
        row.data={**row.data, 'supplement_wait':{key:(now()-timedelta(seconds=1)).isoformat(),
            'other':(now()+timedelta(seconds=30)).isoformat()}}
    def fresh(*args):
        buf = BytesIO()
        Image.new('RGB', (120, 90), 'blue').save(buf, 'JPEG')
        return [(now(),buf.getvalue())]
    monkeypatch.setattr(worker,'capture',fresh)
    engine().dispose()
    assert worker.watch_once(wid) and not current()['supplement']['duplicate']
    with Session(engine()) as db:
        row=db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
        assert row.data['covered']==[key] and set(row.data['supplement_wait'])=={'other'}
