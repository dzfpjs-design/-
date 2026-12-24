"""Camera ownership, shared evidence and physical source isolation."""
from datetime import timedelta
import hashlib
import os
import signal
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker, industry_video_node as node
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents import fire_media_clock, instance_live_video_runner
from generic_agents.fire_adjacent import CameraPipe
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.media_monitor import clock
from generic_agents.models import Audit, MediaGateway, VideoReadReservation as Ticket, now
from generic_agents.video_read_boundary import _watch_open, checked, read_closed
from tests.test_industry_video import station, sample
from tests.test_setup_trial import _ok


@pytest.mark.parametrize('offset',[-.85,.85])
def test_database_time_for_both_sample_and_earlier_frame(monkeypatch,offset):
    # The clock returned by PostgreSQL may differ from the node wall clock.
    at = now()+timedelta(seconds=offset)
    permit = fire_media_clock.ReadPermit(lambda:None,112.,at,100.)
    monkeypatch.setattr(fire_media_clock,'time',SimpleNamespace(monotonic=lambda:100.3))
    pipe = CameraPipe(True,permit.stamp)
    pipe.last = at,b'first',1,1
    old = struct.pack('>qIqI',210000,3 | (1<<31),100210000,5)+b'\xff\xd8A\xff\xd9'
    new = struct.pack('>qII',300000,4,5)+b'\xff\xd8B\xff\xd9'
    r,w = os.pipe()
    with os.fdopen(w,'wb') as dest:
        dest.write(old+new)
    with os.fdopen(r,'rb') as src:
        for _ in range(5):
            assert pipe.read(src) is None
        received,_,_,earlier = pipe.read(src)
    assert received == at+timedelta(milliseconds=300)
    assert earlier[0] == at+timedelta(milliseconds=210)


def test_decoder_exits_at_deadline_even_with_parent_present():
    code = """
import os,runpy,sys,time
guard=runpy.run_path(sys.argv[1])['guard_reader']
guard(dict(watch=True,parent_pid=os.getppid(),deadline=time.monotonic()+.4))
print('ready',flush=True)
time.sleep(60)
"""
    result = subprocess.run([sys.executable,'-c',code,instance_live_video_runner.__file__],
                            timeout=4,capture_output=True)
    assert result.stdout.strip()==b'ready'
    assert result.returncode in (70, -signal.SIGALRM)
    for deadline in (time.monotonic()-1,time.monotonic()+80,float('nan')):
        with pytest.raises(TimeoutError):
            instance_live_video_runner.guard_reader(dict(watch=True,deadline=deadline))


def test_database_clock_fences_reclaimed_owner(client,station,monkeypatch):
    wid,_,current,_,_ = station
    monkeypatch.setattr(worker,'now',lambda: now()+timedelta(days=1))
    p, identity, old, _ = worker._claim(wid)
    assert not worker._claim(wid)
    with Session(engine()) as db, db.begin():
        row = db.get(Watch,identity)
        assert 0 < (row.due-clock(db)).total_seconds() <= 10
        row.due = clock(db)-timedelta(seconds=1)
    assert worker._claim(wid)[2] != old
    worker._blocked(p,identity,old,'save',TimeoutError())
    assert current()['reading'] and not current()['issue']
    with Session(engine()) as db:
        assert db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.video.reclaimed'))
        assert not db.scalar(select(Ticket).filter_by(workspace_id=wid))


def test_stop_can_wait_for_a_claim_without_blocking_its_final_write(station):
    """Overlap the stop API with the two database writes of an in-flight claim."""
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text

    wid, _, current, change, _ = station
    with ThreadPoolExecutor(1) as pool:
        with Session(engine()) as db, db.begin():
            row = db.scalar(select(Watch).filter_by(workspace_id=wid).with_for_update())
            row.data = dict(row.data, lease='in-progress', stream_until=None)
            db.flush()
            stopping = pool.submit(change, 'stop')
            waiting = text('SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted '
                           'AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))')
            deadline = time.monotonic()+5
            while not db.scalar(waiting):
                assert not stopping.done() and time.monotonic() < deadline
                time.sleep(.02)
            db.execute(text("SET LOCAL lock_timeout = '600ms'"))
            row.due = clock(db)+timedelta(seconds=10)
            db.flush()
        assert stopping.result(timeout=5).status_code == 200
    engine().dispose()
    assert not current()['active']


def test_stop_restart_holds_only_old_source_until_closed(client,station,monkeypatch):
    wid,_,current,change,_ = station
    def restart(*args):
        with Session(engine()) as db, db.begin():
            row = db.scalar(select(Watch).filter_by(workspace_id=wid))
            row.due = clock(db)-timedelta(seconds=1)
        assert not worker._claim(wid)
        assert change('check').status_code == 409
        _ok(change('stop'))
        _ok(change('start'))
        with Session(engine()) as db, db.begin():
            ticket = checked(db.scalar(select(Ticket).filter_by(workspace_id=wid)))
            at = clock(db)
            key = ticket.source_key
            assert _watch_open(db,key,at)
            assert not _watch_open(db,key,at+timedelta(seconds=61))
            assert not _watch_open(db,'unrelated',at)
            read_closed(db,worker._Authority(wid,ticket.actor_id),'unrelated')
            assert _watch_open(db,key,at)
        return sample()
    monkeypatch.setattr(worker,'capture',restart)
    assert worker.watch_once(wid)
    assert current()['active'] and not current()['issue'] and not current().get('frame')
    with Session(engine()) as db:
        ticket = checked(db.scalar(select(Ticket).filter_by(workspace_id=wid)))
        assert 'closing_watch' not in ticket.data
        assert not _watch_open(db,ticket.source_key,clock(db))
    monkeypatch.setattr(worker,'capture',sample)
    assert worker.watch_once(wid) and current()['frame']


@pytest.fixture
def live_lock():
    with node.lifetime() as lock:
        yield lock


def test_foreign_volume_or_model_never_claims_a_camera(client,station,monkeypatch,tmp_path,live_lock):
    wid,_,current,_,_ = station
    cfg = {}
    paths = []
    pins = []
    for i in range(2):
        path = tmp_path/str(i)
        path.write_bytes(bytes([i]))
        pins.append(hashlib.sha256(path.read_bytes()).hexdigest())
        paths.append(path)
        cfg[node._MODELS[i]] = str(path)
        cfg[node._PINS[i]] = pins[i]
    monkeypatch.setattr(node,'runtime',lambda:(None,None,cfg))
    monkeypatch.setattr(settings(),'media_allowed_origins','http://127.0.0.1:9997,rtsp://127.0.0.1:8554')
    with pytest.raises(node.Unavailable):
        node.Reader(wid,False)
    token = node.Reader(wid,True).volume
    reader = node.Reader(wid,True,token)
    reader.lock = live_lock
    with pytest.raises(node.Unavailable):
        node.Reader(wid,True,'0'*64)
    assert not worker._claim(wid,reader)
    with Session(engine()) as db, db.begin():
        gateway = db.scalar(select(MediaGateway).filter_by(workspace_id=wid))
        gateway.data = {**gateway.data,'api_origin':'http://127.0.0.1:9997'}
    assert not worker._claim(wid,reader)  # installed models do not match the approved pair
    assert not current()['reading'] and not current()['issue']
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Watch).filter_by(workspace_id=wid))
        row.data = {**row.data,'models':pins}
    marker = reader.directory/'.video-store'
    original = marker.read_bytes()
    marker.write_bytes(b'X'*32)
    with pytest.raises(node.Unavailable):
        worker._claim(wid,reader)
    marker.write_bytes(original)
    paths[0].write_bytes(b'wrong model')
    with pytest.raises(node.Unavailable):
        worker._claim(wid,reader)
    with pytest.raises(node.Unavailable):
        node.Reader(wid,True,token)
    paths[0].write_bytes(bytes([0]))
    reader = node.Reader(wid,True,token)
    reader.lock = live_lock
    assert worker._claim(wid,reader)
    with Session(engine()) as db:
        assert not db.scalar(select(Ticket).filter_by(workspace_id=wid))
