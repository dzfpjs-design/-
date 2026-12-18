"""Loopback only. Retimed consecutive packets reproduce a miss without changing any pixels."""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.evidence import evidence_bytes
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_camera_reports import _ACTION
from generic_agents.models import Audit, Observation, now
from scripts.fire_alert_video import checked
from scripts.fire_wire_probe import source, encode
from tests import test_fire_rtsp_duty as duty

LEDGER = '08be03a2c35ec389e80e19a2df9ae3d4671c40d290484a38421ef2effa6c386c'


def paced(directory):
    root = Path(os.environ['GA_FIRE_TEMPORAL'])
    rows = json.loads(checked(root/'网关逐帧复核/pos07/relay/result.json', LEDGER))['rows'][445:448]
    assert [v['frame'] for v in rows] == [445,446,447]
    assert [v['primary'] >= .5 for v in rows] == [False,True,False]
    _, clip, _ = source(root/'FIRESENSE', 'pos07')
    encoded = directory/'original.mkv'
    target = directory/'paced.mkv'
    encode(os.environ['GA_FIRE_ENCODER'],clip,encoded)
    subprocess.run([os.environ['GA_VIDEO_DECODER_PYTHON'], str(Path(__file__).with_name('fire_adjacent_packets.py')),
                    encoded,target,*[v['jpeg'] for v in rows]], check=True, timeout=30)
    return target,rows


def proof(wid, rows, subject):
    with Session(engine()) as db:
        alarm, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all()
        signal = db.get(Observation, alarm.signal_id)
        assert signal.source_id == subject['source_id'] and signal.entity_id == subject['entity_id']
        events = {r.action:r.data for r in db.scalars(select(Audit).filter_by(
            workspace_id=wid,object_id=alarm.signal_id))}
        meta, receipt = events['industry.video.frame'], events[_ACTION]
        hint = meta['adjacent']
        assert hint['trigger_ordinal'] == meta['media_clock']['ordinal']+1
        delta = hint['trigger_pts_us']-meta['media_clock']['pts_us']
        assert 139000 <= delta <= 141000
        assert hint['trigger_sha'] == rows[2]['jpeg']
        assert abs(hint['trigger_probability']-rows[2]['primary']) < .0001
        _, raw = evidence_bytes(db,SimpleNamespace(workspace_id=wid),receipt['image'])
        assert sha256(raw).hexdigest() == receipt['sha'] == rows[1]['jpeg']
        assert abs(signal.data['attributes']['smoke_probability']-rows[1]['primary']) < .0001
        return dict(pts_delta_us=delta, recovered=receipt['sha'], trigger=hint['trigger_sha'])


@pytest.mark.skipif(os.getenv('GA_FIRE_ADJACENT_TRIAL') != '1', reason='Private RTSP and Chrome')
def test_credentialed_lookback_reaches_duty_on_correct_camera(client, account, monkeypatch, tmp_path):
    assert settings().video_watch_adjacent
    path, rows = paced(tmp_path)
    out = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for station in duty._station(client,account):
        wid,url,_,change,_ = station
        duty._ok(change('stop'))
        subjects = dict([next(iter(duty.devices(client,url)))])
        with ExitStack() as stack:
            api,rtsp,names,pubs = duty.gateway(stack,[path],tmp_path,passthrough=True)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
            monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
            channels = duty.connect(client,url,subjects,names,api,rtsp)
            with duty._duty_browser(client,account,station,monkeypatch,tmp_path,viewer=duty.__file__) as (_,browser):
                with duty.runner(wid,tmp_path,trace=True) as worker:
                    start = now()
                    deadline = time.monotonic()+40
                    while time.monotonic()<deadline:
                        assert worker.poll() is None and browser.poll() is None and pubs[0].poll() is None
                        trace, = duty.records(wid,channels,subjects,start)
                        (tmp_path/'progress.json').write_text(json.dumps(trace))
                        assert not trace['issue']
                        if any(a['shown'] is not None for a in trace['alarms']):
                            break
                        time.sleep(.35)
                    else:
                        pytest.fail('No visible alert from the expected source')
                    alarm, = trace['alarms']
                    assert alarm['new'] and alarm['shown'] >= alarm['alarm']
                    duty.stop(client,url+'/video-watch',next(iter(channels.values())))
                (tmp_path/'stop').write_text('1')
            engine().dispose()
            report = proof(wid,rows,next(iter(subjects.values())))
            report['alarm'] = alarm
            batches = [json.loads(line) for line in (tmp_path/'committed.jsonl').read_text().splitlines()]
            picked, = [b for b in batches if b['signal'] and b['selected'] in {
                f['at'] for f in b['frames'] if f['jpeg']==report['recovered']}]
            ordinary = [f for f in picked['frames'] if 'adjacent' not in f]
            assert len(ordinary) == len(picked['frames'])-1 and all(not f['alarm'] for f in ordinary)
            assert all(f['jpeg'] != report['recovered'] for f in ordinary)
            report['routine_samples'] = len(ordinary)
            report['routine_max'] = max(f['p'] for f in ordinary)
            report['displayed_cards'] = int((tmp_path/'visible').read_text())
            assert report['displayed_cards'] == 1
            (out/'result.json').write_text(json.dumps(report,sort_keys=True))
            (out/'delivery.png').write_bytes((tmp_path/'delivery.png').read_bytes())
