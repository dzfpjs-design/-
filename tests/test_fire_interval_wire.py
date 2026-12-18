"""Real H.264 packets with an intentionally paced miss on a disposable camera gateway."""
from contextlib import ExitStack
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from itertools import islice
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace


# The H.264 reader emits each picture on receipt of the next packet. Keep
# 153 and 157 inside the 250 ms sampling gap across *repeated* bursts.
# The assertions on decoded ordinary frames below verify the actual cadence.
TICKS = (0, 42, 90, 132, 175, 352, 390, 432, 480)
CYCLE = 805
LEAD = 8
LEDGER = '7543fe7e956e999911c4b684a376f0009caad634c52f71a0b625df542cdb1e6f'


def pace(source, target, fingerprints):
    import av
    assert len(fingerprints) == len(TICKS)
    with av.open(source) as feed, av.open(target, 'w') as out:
        track = out.add_stream_from_template(feed.streams.video[0])
        coded = [(bytes(p), p.is_keyframe) for p in islice(feed.demux(video=0), 150, 159)]
        assert len(coded) == len(TICKS) and coded[0][1]
        for cycle in range(90):
            for i, (raw, key) in enumerate(coded):
                # Finish probing with a harmless keyframe before the first burst.
                if cycle < LEAD and i:
                    break
                packet = av.Packet(raw)
                packet.is_keyframe = key
                packet.stream = track
                packet.time_base = Fraction(1, 1000)
                packet.pts = packet.dts = cycle*CYCLE + TICKS[i]
                packet.duration = CYCLE if cycle < LEAD else (*TICKS, CYCLE)[i+1]-TICKS[i]
                out.mux(packet)
    with av.open(target) as stream:
        sample = list(islice(stream.decode(video=0), LEAD, LEAD+2*len(TICKS)))
        assert len(sample) == 2*len(TICKS)
        for n, frame in enumerate(sample):
            cycle, i = divmod(n, len(TICKS))
            assert round(frame.time*1000) == (LEAD+cycle)*CYCLE + TICKS[i]
            image = frame.to_image()
            image.thumbnail((1280, 720))
            buf = BytesIO()
            image.save(buf, format='JPEG', quality=72, optimize=False)
            assert sha256(buf.getvalue()).hexdigest() == fingerprints[i]


if __name__ == '__main__':
    # The private PyAV interpreter has no application packages installed.
    pace(sys.argv[1], sys.argv[2], sys.argv[3:])
    sys.exit(0)


import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.evidence import evidence_bytes
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_camera_reports import _ACTION
from generic_agents.models import Audit, Observation, VideoReadReservation, now
from scripts.fire_alert_video import checked
from scripts.fire_wire_probe import source, encode
from tests import test_fire_rtsp_duty as duty


def paced(directory):
    root = Path(os.environ['GA_FIRE_TEMPORAL'])
    data = json.loads(checked(root/'网关逐帧复核/pos03/relay/result.json', LEDGER))
    rows = data['rows'][150:159]
    assert [r['frame'] for r in rows] == list(range(150,159))
    assert [r['frame'] for r in rows if r['primary'] >= .5] == [157]
    entry, clip, _ = source(root/'FIRESENSE', 'pos03')
    assert entry['sha256'] == data['key']
    encoded, target = directory/'encoded.mkv', directory/'paced.mkv'
    encode(os.environ['GA_FIRE_ENCODER'], clip, encoded)
    subprocess.run([os.environ['GA_VIDEO_DECODER_PYTHON'], __file__, encoded, target,
                    *[r['jpeg'] for r in rows]], check=True, timeout=40)
    return target, {r['frame']:r for r in rows}


def proof(wid, rows, subject, channel, batches):
    with Session(engine()) as db:
        alarm, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all()
        signal = db.get(Observation, alarm.signal_id)
        assert signal.source_id == subject['source_id'] and signal.entity_id == subject['entity_id']
        events = {e.action:e.data for e in db.scalars(select(Audit).filter_by(
            workspace_id=wid, object_id=alarm.signal_id))}
        meta, receipt = events['industry.video.frame'], events[_ACTION]
        hint = meta['adjacent']
        assert hint['side']=='end' and hint['trigger_ordinal']==meta['media_clock']['ordinal']+1
        delta = hint['trigger_pts_us']-meta['media_clock']['pts_us']
        assert abs(delta-(TICKS[8]-TICKS[7])*1000) <= 1000
        assert hint['trigger_sha']==rows[158]['jpeg']
        assert abs(hint['trigger_probability']-rows[158]['primary']) <= .0001
        _, raw = evidence_bytes(db, SimpleNamespace(workspace_id=wid),receipt['image'])
        assert sha256(raw).hexdigest()==receipt['sha']==rows[157]['jpeg']
        assert abs(signal.data['attributes']['smoke_probability']-rows[157]['primary']) <= .0001
        picked, = [b for b in batches if b['signal']==signal.id and any(
            f.get('adjacent') and f['at']==b['selected'] for f in b['frames'])]
        assert picked['channel']==channel
        ticket = db.get(VideoReadReservation,picked['receipt'])
        assert ticket.channel_id==channel and ticket.workspace_id==wid
        # The anchor may be in another batch, but never another reservation.
        frames = [f for b in batches if b['receipt']==picked['receipt'] for f in b['frames']]
        recovered, = [f for f in frames if f.get('adjacent')]
        assert recovered['alarm'] and recovered['jpeg']==receipt['sha']
        assert recovered['at']==picked['selected'] and recovered['adjacent']==hint
        end = hint['trigger_ordinal']
        ordinary = [f for f in frames if not f.get('adjacent')]
        assert not any(f['alarm'] or f['jpeg']==receipt['sha'] for f in ordinary)
        # RTSP startup jitter moves the first ordinary sample by one
        # picture. Verify the actual adjacent pair, its clocks and both
        # frozen scores instead of assuming one exact startup phase.
        anchor, = [f for f in ordinary if f['ordinal']==end]
        prior = ordinary[ordinary.index(anchor)-1]
        left = 158 - (end-prior['ordinal'])
        assert left in (154,155)
        assert abs(anchor['pts']-prior['pts']-(TICKS[8]-TICKS[left-150])*1000)<=1000
        for number, index in ((prior['ordinal'],left), (end,158)):
            original, = [f for f in ordinary if f['ordinal']==number]
            assert original['jpeg']==rows[index]['jpeg']
            assert abs(original['p']-rows[index]['primary']) <= .0001
            assert abs(original['s']-rows[index]['secondary']) <= .0001
        assert abs(recovered['s']-rows[157]['secondary']) <= .0001
        return dict(pts_delta_us=delta, ordinary_pair=[left,158],
                    recovered=receipt['sha'], trigger=hint['trigger_sha'],
                    routine_samples=len(ordinary), routine_max=max(f['p'] for f in ordinary))


@pytest.mark.skipif(os.getenv('GA_FIRE_INTERVAL_TRIAL')!='1', reason='Private camera interval integration')
def test_interval_review_recovers_original_photo_and_notifies_once(client,account,monkeypatch,tmp_path):
    assert settings().video_watch_adjacent and settings().video_watch_interval_review
    path, rows = paced(tmp_path)
    out = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    for station in duty._station(client,account):
        wid,url,_,change,_ = station
        duty._ok(change('stop'))
        subjects = dict([next(iter(duty.devices(client,url)))])
        with ExitStack() as stack:
            api,rtsp,names,pubs = duty.gateway(stack,[path],tmp_path,passthrough=True)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
            monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
            channels = duty.connect(client,url,subjects,names,api,rtsp)
            channel, = channels.values()
            endpoint = url+'/video-watch'
            with duty._duty_browser(client,account,station,monkeypatch,tmp_path,viewer=duty.__file__) as (_,browser):
                with duty.runner(wid,tmp_path,trace=True) as worker:
                    start = now()
                    deadline = time.monotonic()+40
                    while time.monotonic()<deadline:
                        assert all(p.poll() is None for p in (worker,browser,*pubs))
                        trace, = duty.records(wid,channels,subjects,start)
                        (tmp_path/'progress.json').write_text(json.dumps(trace))
                        assert not trace['issue']
                        if any(a['shown'] is not None for a in trace['alarms']):
                            break
                        time.sleep(.35)
                    else:
                        pytest.fail('No visible interval alarm on the expected camera')
                    alarm, = trace['alarms']
                    assert alarm['new'] and alarm['shown']>=alarm['alarm']
                    with Session(engine()) as db:
                        event, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all()
                        photo = url+'/tasks/'+event.task_id+'/frames/'+event.signal_id
                    response = client.get(photo)
                    assert response.status_code==200 and 'no-store' in response.headers['cache-control']
                    assert sha256(response.content).hexdigest()==rows[157]['jpeg']
                row, = [r for r in duty._ok(client.get(endpoint))['rows'] if r['channel_id']==channel]
                preview = endpoint+'/'+row['grant_id']+'/frame/'+row['frame']['signal']
                assert client.get(preview).status_code==200
                duty.stop(client,endpoint,channel)
                (tmp_path/'stop').write_text('1')
            engine().dispose()
            assert not any(r['active'] for r in duty._ok(client.get(endpoint))['rows'])
            assert client.get(preview).status_code==404
            batches = [json.loads(s) for s in (tmp_path/'committed.jsonl').read_text().splitlines()]
            report = proof(wid,rows,next(iter(subjects.values())),channel,batches)
            report['alarm'] = alarm
            report['displayed_cards'] = int((tmp_path/'visible').read_text())
            assert report['displayed_cards']==1
            (out/'result.json').write_text(json.dumps(report,sort_keys=True))
            (out/'delivery.png').write_bytes((tmp_path/'delivery.png').read_bytes())
