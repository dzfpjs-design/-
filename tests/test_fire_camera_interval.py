"""A camera replay with the original inter-photo gaps, real inference and an isolated workspace."""
import hashlib
import json
import os
import subprocess
from pathlib import Path
import time

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.models import VideoReadReservation,Observation,now
from generic_agents.fire_media_clock import Capture
from tests.test_industry_video import _station,process
from tests.test_fire_continuous_watch import start
from tests.test_setup_trial import _ok

PICTURES = '2b2847005f41b0eed2c4b0e53c6b84eae9511640787941d1b8c207500eacac43'


def frames(root):
    data = (root/'pictures.json').read_bytes()
    assert hashlib.sha256(data).hexdigest()==PICTURES
    for item in json.loads(data)['frames']:
        pin = item['files']['72']
        raw = (root/(pin+'.jpg')).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==pin
        yield item['second'],raw


@pytest.mark.skipif(not os.getenv('GA_PLUME_INTERVAL'),reason='Private archive of historical observations')
def test_short_view_keeps_single_incident(client,account,monkeypatch,tmp_path):
    images = list(frames(Path(os.environ['GA_PLUME_INTERVAL'])))
    assert [second for second,_ in images]==[0,7,16,23,31,37,46,53,60]
    for station in _station(client,account):
        wid,current,change = start(client,station)
        url = station[1]
        began = time.monotonic()
        seen,receipts = [],set()
        first = {}
        ordered = []
        def replay(gateway,channel,deadline,validate,submit):
            # A one-minute authorization excludes the frame exactly at 60s.
            # Use a new reservation for that picture, with no artificial filler frames.
            segment = images[:-1] if not seen else images[-1:]
            for index,(second,raw) in enumerate(segment):
                time.sleep(max(0,began+second-time.monotonic()))
                validate()
                assert time.monotonic()<deadline
                batch = Capture()
                batch.append((now(),raw))
                batch.media.append((second*1000000,index+1))
                submit(batch)
                status = current()
                assert not status.get('issue'),status.get('issue')
                latest = status['latest']
                assert latest['count']==1
                if latest.get('signal') and latest['signal'] not in receipts:
                    receipts.add(latest['signal'])
                    ordered.append(latest['signal'])
                    process(wid)
                tasks = _ok(client.get(url+'/tasks'))['items']
                seen.append(dict(second=second,alarm=latest['alarm'],tasks=len(tasks),
                                 receipts=len(receipts),elapsed=round(time.monotonic()-began,3)))
                if not second:
                    original = status['frame']['signal']
                    preview = url+'/video-watch/'+status['grant_id']+'/frame/'+original
                    assert client.get(preview).content==raw
                    task, = tasks
                    first.update(signal=original,preview=preview,task=task)
        monkeypatch.setattr(worker,'read_segment',replay)
        assert worker.watch_once(wid)
        assert not current().get('issue') and len(seen)==8, seen
        engine().dispose()
        time.sleep(max(0,began+60-time.monotonic()))
        assert worker.watch_once(wid)
        assert not current().get('issue') and len(seen)==9, seen
        engine().dispose()
        with Session(engine()) as db:
            counts = {table.__name__:db.scalar(select(func.count()).select_from(table).filter_by(workspace_id=wid))
                      for table in (IndustryAlarm,Observation,VideoReadReservation)}
        (tmp_path/'sequence.json').write_text(json.dumps(dict(reads=seen,counts=counts)))
        assert len(seen)==9 and all(s['tasks']==1 for s in seen)
        assert len(receipts)==8 and counts['Observation']==8
        assert [s['alarm'] for s in seen]==[True]*8+[False]
        assert counts['VideoReadReservation']==2 and counts['IndustryAlarm']==8
        detail = _ok(client.get(url+'/tasks/'+first['task']['id']))
        assert any(r.get('frame')==first['signal'] for r in detail['incident_evidence']['items'])
        linked = {r['frame'] for r in detail['incident_evidence']['items'] if r.get('triggered')}
        assert linked==receipts
        marked=[r for r in detail['incident_evidence']['items'] if r.get('same_camera_pair')]
        assert len(marked)==2 and {r['frame'] for r in marked}=={first['signal'],ordered[-1]}
        assert all(r.get('smoke_regions') for r in marked)
        from tests.test_fire_hint_browser import _workbench
        with _workbench(station,monkeypatch) as desk:
            pins = [hashlib.sha256(raw).hexdigest() for _,raw in images[:8]]
            payload = [desk,account[0],account[1],pins,str(tmp_path)]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],str(Path(__file__).with_name('fire_interval_screen.py'))],
                           input=json.dumps(payload),text=True,check=True,timeout=60)
        _ok(change('stop'))
        assert client.get(first['preview']).status_code==404
        reloaded = _ok(client.get(url+'/tasks/'+first['task']['id']))
        assert not any(r.get('same_camera_pair') for r in reloaded['incident_evidence']['items'])


@pytest.mark.skipif(not os.getenv('GA_PLUME_INTERVAL'),reason='Private archive of historical observations')
@pytest.mark.parametrize('change_case',['same','other_position','second_region','signed','stale','out_of_order','missing'])
def test_sparse_is_not_continuity(client,account,monkeypatch,change_case):
    from generic_agents.models import Audit
    from tests.test_industry_tasks import _post
    pictures = list(frames(Path(os.environ['GA_PLUME_INTERVAL'])))[:2]
    # A compact negative control. Artificial times and detector outputs never
    # enter the 60-second replay, site data or business statistics.
    for station in _station(client,account):
        wid,current,_ = start(client,station)
        seen = []
        def infer(batch,*_):
            box = [.02,.7,.05,.74]
            if change_case=='other_position' and seen:
                box = [.60,.70,.64,.74]
            candidate = dict(smoke_probability=.81,alarm=True,follow_up=True,secondary_score=.71,
                             box=box,follow_up_box=box,secondary_box=box,category='alert',
                             reason='疑似烟雾',visibility='detail')
            if change_case=='stale' and seen:
                candidate['observation_issue']='stale'
            if change_case=='second_region' and seen:
                candidate['other_primary']=[dict(score=.8,box=[.45,.7,.5,.74])]
            return [candidate]

        def capture(gateway,channel,deadline,validate,submit):
            for index,(_,raw) in enumerate(pictures):
                if index:
                    time.sleep(2.6)
                validate()
                capture = Capture()
                capture.append((now(),raw))
                capture.media.append((0 if change_case=='out_of_order' else round(index*2.7e6),index+1))
                submit(capture)
                seen.append(current()['latest']['signal'])
                process(wid)
                if index:
                    continue
                if change_case=='signed':
                    alert, = _ok(client.get(station[1]+'/alerts'))['items']
                    uri = station[1]+'/tasks/'+alert['id']
                    _post(current.staff,uri,_ok(current.staff.get(uri)),'accept')
                if change_case=='missing':
                    with Session(engine()) as db,db.begin():
                        rec = db.scalar(select(Audit).filter_by(workspace_id=wid,
                                        action='industry.video.frame',object_id=seen[0]))
                        rec.data={**rec.data,'receipt':'unknown'}
        monkeypatch.setattr(worker,'read_segment',capture)
        monkeypatch.setattr(worker,'infer',infer)
        assert worker.watch_once(wid) and len(seen)==2 and not current()['issue']
        engine().dispose()
        with Session(engine()) as db:
            alarms = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all()
            assert len(alarms)==2 and len({a.task_id for a in alarms})==(1 if change_case=='same' else 2)
            reports = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame')).all()
            assert len(reports)==2 and all(not r.data.get('continuity',{}).get('previous')
                                           if r.data.get('continuity') else True for r in reports)
