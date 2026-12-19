"""Only whole authorized samples may survive a broken watch read."""
from datetime import timedelta
import tempfile
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_inference as inference, industry_video_worker as worker, media
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.models import Audit, Observation, now
from tests.test_industry_video import process, sample, station  # noqa: F401
from tests.test_setup_trial import _ok


def pipe(monkeypatch, frames, *, tail=b'', hang=False, end=None, seconds=4):
    stream = b''.join(struct.pack('>I',len(frame))+frame for frame in frames)+tail
    source = ['same']
    origins = []
    def identity(*args):
        if origins and end:
            end(source)
        origins.append(source[0])
        return dict(source_id=source[0])

    def decoder(args,**kwargs):
        # Exercise the actual length prefix, payload, EOF and bounded process cleanup.
        with tempfile.TemporaryFile() as src:
            src.write(stream)
            src.seek(0)
            read = src.fileno()
            code = ('import os,sys,time;sys.stdin.buffer.readline();'
                    'sys.stdout.buffer.write(os.fdopen(int(sys.argv[1]),"rb").read());'
                    'sys.stdout.buffer.flush();time.sleep(float(sys.argv[2]))')
            return subprocess.Popen([sys.executable,'-c',code,str(read),'8' if hang else '0'],
                                    pass_fds=(read,),**kwargs)
    monkeypatch.setattr(media,'source_state',identity)
    monkeypatch.setattr(media,'stream_url',lambda *args:'rtsp://127.0.0.1:8554/hill')
    monkeypatch.setattr(inference,'runtime',lambda:(None,sys.executable,None))
    monkeypatch.setattr(inference,'subprocess',SimpleNamespace(
        Popen=decoder,PIPE=subprocess.PIPE,DEVNULL=subprocess.DEVNULL))
    monkeypatch.setattr(worker,'capture',lambda g,c,p,s:inference.capture(g,c,p,min(seconds,s)))
    return origins


@pytest.mark.parametrize('case',['empty','half_first','changed','stopped','malformed'])
def test_no_unverified_observation(station,monkeypatch,case):  # noqa: F811
    wid,_,current,change,_ = station
    raw = sample()[0][1]
    def end(source):
        if case=='changed':
            source[0]='other'
        if case=='stopped':
            _ok(change('stop'))
    tail = struct.pack('>I',len(raw))+raw[:30] if case=='half_first' else b''
    frames = [] if case in ('empty','half_first') else [raw]
    if case=='malformed':
        frames.append(b'not a jpeg')
    pipe(monkeypatch,frames,tail=tail,end=end)
    monkeypatch.setattr(worker,'infer',lambda *a:pytest.fail('Unverified image reached detector'))
    assert worker.watch_once(wid)
    assert current()['active']==(case!='stopped') and current()['latest'] is None
    with Session(engine()) as db:
        assert db.scalar(select(Observation).filter_by(workspace_id=wid)) is None


@pytest.mark.parametrize('case',['eof','broken_last','timeout'])
def test_saves_first_alarm_and_marks_read_interruption(client,station,monkeypatch,case):  # noqa: F811
    wid,url,current,change,_ = station
    raw = sample()[0][1]
    n = 4 if case=='broken_last' else 1
    tail = struct.pack('>I',len(raw))+raw[:50] if case!='eof' else b''
    origins = pipe(monkeypatch,[raw]*n,tail=tail,hang=case=='timeout',seconds=.8 if case=='timeout' else 4)
    def detect(batch,*args):
        assert len(batch)==n and all(x==raw for _,x in batch)
        return [dict(secondary_score=.8,smoke_probability=.87 if not i else .07,alarm=not i,follow_up=not i,
                     category='broad' if not i else 'clear',reason='疑似烟雾' if not i else '画面清晰')
                for i in range(n)]
    monkeypatch.setattr(worker,'infer',detect)
    assert worker.watch_once(wid)
    engine().dispose()
    row = current()
    assert origins==['same','same']
    assert row['latest']['alarm'] and row['latest']['count']==n
    assert row['issue'] and row['latest']['incomplete']
    assert not row['overdue'] and not row['reading']
    assert client.get(url+'/video-watch/'+row['grant_id']+'/frame/'+row['frame']['signal']).content==raw
    with Session(engine()) as db:
        watch = db.scalar(select(Watch).filter_by(workspace_id=wid))
        assert watch.data['alarm_interrupted'] and now()<watch.due<=now()+timedelta(seconds=10)
        assert db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.video.interrupted',
                                                  object_id=watch.id))
    process(wid)
    assert len(_ok(client.get(url+'/tasks'))['items'])==1
    monkeypatch.setattr(worker,'capture',sample)
    monkeypatch.setattr(worker,'infer',lambda *args:[dict(secondary_score=.01,smoke_probability=.02,alarm=False,follow_up=False,
                                                        category='clear',reason='画面清晰')])
    _ok(change('check'))
    assert worker.watch_once(wid)
    assert not current()['issue'] and not current()['latest'].get('incomplete')
    assert len(_ok(client.get(url+'/tasks'))['items'])==1


def test_claim_and_retry_do_not_hide_stale_result(client,station):  # noqa: F811
    wid,_,current,change,_ = station
    assert worker.watch_once(wid)
    before = current()
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(Watch).filter_by(workspace_id=wid))
        old = (now()-timedelta(seconds=80)).isoformat()
        watch.data = dict(watch.data,analyzed_through=old,
                          latest=dict(watch.data['latest'],at=old),lease='scheduled')
        watch.due = now()+timedelta(seconds=45)
    engine().dispose()
    delayed = current()
    assert delayed['overdue'] and delayed['last_received']==old
    assert delayed['latest']['alarm'] and before['frame']==delayed['frame']
    _ok(change('stop'))
    assert not current()['overdue'] and not current().get('last_received')
    _ok(change('start'))
    assert not current()['overdue'] and current()['latest'] is None


def test_revoked_poll_check_rejected_before_scheduling(client,station):  # noqa: F811
    from generic_agents.models import MediaChannel
    wid,url,current,_,_ = station
    before = current()
    with Session(engine()) as db, db.begin():
        channel = db.get(MediaChannel,before['channel_id'])
        channel.data = dict(channel.data,read_authorized=False)
    command = {key:before[key] for key in ('grant_id','grant_version','version')}
    assert client.put(url+'/video-watch',json=dict(command,action='check')).status_code in (403,409)
    with Session(engine()) as db:
        row = db.scalar(select(Watch).filter_by(workspace_id=wid))
        assert row.version==before['version'] and not row.data.get('requested')


@pytest.mark.parametrize('fault',['stale','frozen'])
def test_detail_does_not_override_camera_fault(station,monkeypatch,fault):  # noqa: F811
    wid,_,current,change,_ = station
    result = dict(smoke_probability=.03,secondary_score=.01,alarm=False,follow_up=False,
                  category='clear',reason='画面清晰',visibility='detail')
    monkeypatch.setattr(worker,'infer',lambda *a:[dict(result,needs_observation=True,observation_issue=fault,
                                                       observation_reason='请调看其他机位。')])
    assert worker.watch_once(wid)
    engine().dispose()
    assert not current()['overdue'] and current()['latest']['camera_fault']==fault
    _ok(change('check'))
    monkeypatch.setattr(worker,'infer',lambda *a:[result])
    assert worker.watch_once(wid)
    assert not current()['latest'].get('camera_fault')


def test_freshness_cannot_be_extended_by_lease_or_server_retry():
    from generic_agents.industry_video import freshness
    at = now()
    stamp = (at-timedelta(seconds=60)).isoformat()
    row = dict(started_at=stamp)
    assert freshness(row,at)==(None,False)
    assert freshness(row,at+timedelta(microseconds=1))==(None,True)
    old = (at-timedelta(seconds=120)).isoformat()
    assert freshness(dict(received_through=stamp,latest={'at':old}),at)==(stamp,False)
    assert freshness(dict(latest={'at':old}),at)==(old,True)
    for invalid in ('bad',at.replace(tzinfo=None).isoformat(),(at+timedelta(days=1)).isoformat()):
        assert freshness(dict(analyzed_through=invalid),at)==(None,True)
