"""Crash a real camera-only process while eight loopback RTSP streams are live."""
from contextlib import ExitStack
from datetime import datetime, timedelta
from io import BytesIO
from itertools import islice
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import UUID

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.media_monitor import clock
from generic_agents.models import Audit, VideoReadReservation as Ticket
from generic_agents.video_read_boundary import checked
from tests.test_fire_gateway_burst import devices
from tests.test_fire_rtsp_duty import connect, gateway, sources, stop
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _wait(children, deadline, probe):
    while time.monotonic() < deadline:
        for proc in children:
            assert proc.poll() is None, f'Process {proc.pid} exited with {proc.returncode}'
        if result := probe():
            return result
        time.sleep(.25)
    raise TimeoutError(probe.__name__)


def _launch(stack, args, env, paths, deadline):
    workers = {}
    for path in paths:
        with path.open('w') as out, path.with_suffix('.err').open('w') as err:
            proc = subprocess.Popen(args, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL)
        stack.callback(_stop, proc)
        workers[path] = proc

    def identities():
        ids = {}
        for path, proc in workers.items():
            match = re.search(r'^ready ([0-9a-f-]{36})$', path.read_text(), re.M)
            if not match:
                return None
            ids[str(UUID(match[1]))] = proc
        assert len(ids) == len(workers)
        return ids

    return _wait(workers.values(), min(deadline, time.monotonic()+15), identities)


def _in_progress(wid, readers, channels):
    with Session(engine()) as db:
        rows = db.execute(select(Watch, Ticket).join(Ticket, Ticket.id == Watch.data['receipt'].as_string())
            .where(Watch.workspace_id == wid, Ticket.workspace_id == wid, Watch.enabled.is_(True),
                   Watch.data['lease'].as_string().is_not(None))).all()
        if {w.channel_id for w, _ in rows} != channels:
            return None
        at = clock(db)
        live = {reader: [] for reader in readers}
        for w, ticket in rows:
            if w.data['stream_until'] <= at.timestamp()+2:
                return None
            capture = w.data.get('capture') or {}
            if capture.get('receipt') != ticket.id or capture.get('samples',0) < 1:
                return None
            assert ticket.channel_id == w.channel_id and ticket.source_key == w.data['endpoint']
            assert checked(ticket).created_at <= datetime.fromisoformat(capture['last'])
            live[ticket.data['reader']].append((w.id, ticket))
        assert sorted(map(len, live.values())) == [4,4]
        return live


def _recovered(wid, lost, readers):
    with Session(engine()) as db:
        events = db.scalars(select(Audit).where(Audit.workspace_id == wid,
            Audit.action.in_(['industry.video.captured', 'industry.video.reclaimed']))).all()
        taken = {(e.object_id,e.data['receipt']) for e in events
                 if e.action == 'industry.video.reclaimed' and e.data['stage']=='reading'}
        captures = {(e.object_id,e.data['receipt']):e.data for e in events if e.action=='industry.video.captured'}
        tickets = db.scalars(select(Ticket).filter_by(workspace_id=wid).order_by(Ticket.created_at)).all()
        resumed = {}
        for watch, old in lost:
            end = old.created_at + timedelta(seconds=old.data['receipt']['request']['seconds'])
            assert (watch,old.id) not in captures
            for new in tickets:
                if new.source_key != old.source_key or new.id == old.id or new.created_at < old.created_at:
                    continue
                assert checked(new).created_at >= end
                assert new.channel_id == old.channel_id and new.data['reader'] in readers
                if frame := captures.get((watch,new.id)):
                    assert (watch,old.id) in taken
                    first = datetime.fromisoformat(frame['first'])
                    assert frame['samples'] > 0 and first >= new.created_at
                    resumed.setdefault(new.channel_id,first)
                    break
        return resumed if len(resumed)==len(lost) else None


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL')!='recovery', reason='Opt in to local node failover')
def test_killed_reader_recovers_all_cameras(client, account, monkeypatch, tmp_path):
    deadline = time.monotonic()+105
    db_url = make_url(os.environ['GA_DATABASE_URL'])
    assert db_url.host=='127.0.0.1' and db_url.database.startswith('ga_test_') and engine().url==db_url
    clips = sources((Path(os.environ['GA_FIRE_TEMPORAL'])/'FIRESENSE').resolve(), True)
    assert len(clips)==8
    for wid,url,_,change,_ in _station(client, account):
        _ok(change('stop'))
        mapping = dict(islice(devices(client,url),len(clips)))
        with ExitStack() as media:
            api,rtsp,names,pubs = gateway(media,clips,tmp_path)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
            monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
            channels = set(connect(client,url,mapping,names,api,rtsp).values())
            env = dict(os.environ, GA_VIDEO_WATCH_READERS='4', GA_STORAGE_DIR=str(settings().storage_dir))
            args = [sys.executable,'-u','-m','generic_agents.industry_video_node','--workspace',wid,'--local']
            pin = subprocess.check_output([*args,'--prepare'], env=env, timeout=15, text=True).strip()
            assert re.fullmatch('[0-9a-f]{64}',pin)
            args += ['--volume',pin]
            with ExitStack() as stack:
                workers = _launch(stack,args,env,[tmp_path/'first',tmp_path/'second'],deadline)
                active = _wait([*workers.values(),*pubs], min(deadline,time.monotonic()+25),
                               lambda: _in_progress(wid,workers,channels))
                victim, lost = next(iter(active.items()))
                proc = workers.pop(victim)
                with Session(engine()) as db:
                    killed_at = clock(db)
                proc.kill()
                assert proc.wait(timeout=5) < 0
                interrupted = _ok(client.get(url+'/video-watch'))['rows']
                affected = {t.channel_id for _,t in lost}
                assert {r['channel_id'] for r in interrupted if r['issue']=='视频中断，等待重新连接'} == affected
                assert not any(r['streaming'] or r['reading'] for r in interrupted if r['channel_id'] in affected)
                replacement = _launch(stack,args,env,[tmp_path/'third'],deadline)
                assert not set(replacement).intersection(active)
                workers.update(replacement)
                resumed = _wait([*workers.values(),*pubs], min(deadline,time.monotonic()+70),
                                lambda: _recovered(wid,lost,workers))

            # Only the API process remains. Read actual, persisted observations from a fresh connection.
            engine().dispose()
            rows = _ok(client.get(url+'/video-watch'))['rows']
            assert {row['channel_id'] for row in rows if row['current']} == channels
            photos = {}
            for row in rows:
                if row['channel_id'] in resumed:
                    latest = row['latest']
                    assert datetime.fromisoformat(latest['at']) >= resumed[row['channel_id']]
                    assert latest['count'] > 0 and 0 <= latest['score'] <= 1
                if row['current'] and row['frame']:
                    path = url+'/video-watch/'+row['grant_id']+'/frame/'+row['frame']['signal']
                    response = client.get(path)
                    assert response.status_code == 200 and 'no-store' in response.headers['cache-control']
                    with Image.open(BytesIO(response.content)) as photo:
                        photo.load()
                        assert photo.format=='JPEG' and min(photo.size)>1
                    photos[row['channel_id']] = path
            assert photos
            for channel,path in photos.items():
                stop(client,url+'/video-watch',channel)
                assert client.get(path).status_code == 404
            seconds = [(at-killed_at).total_seconds() for at in resumed.values()]
            assert max(seconds) < 30
            print(f'8 cameras, 2 readers, {len(resumed)} recovered, first frame after kill '
                  f'{min(seconds):.2f}–{max(seconds):.2f}s, {len(photos)} photos read then revoked')


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') != 'partition', reason='Two loopback camera gateways')
def test_two_gateways_do_not_shorten_each_others_reads(client, account, monkeypatch, tmp_path):
    """An uninterrupted capture longer than the old 12s boundary on both readers."""
    url_db = make_url(os.environ['GA_DATABASE_URL'])
    assert url_db.host == '127.0.0.1' and url_db.database.startswith('ga_test_') and engine().url == url_db
    clips = sources((Path(os.environ['GA_FIRE_TEMPORAL']) / 'FIRESENSE').resolve(), True)
    assert len(clips) == 8
    for wid, url, _, change, _ in _station(client, account):
        _ok(change('stop'))
        endpoint = url + '/video-watch'
        items = list(dict(islice(devices(client, url), 8)))
        assert len(items) == 8
        with ExitStack() as media:
            groups = []
            for i in range(2):
                path = tmp_path / f'gateway-{i}'
                path.mkdir()
                groups.append(gateway(media, clips[i*4:i*4+4], path))
            origins = ','.join(origin for group in groups for origin in group[:2])
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', origins)
            monkeypatch.setattr(settings(), 'media_allowed_origins', origins)
            channels, lanes, senders = set(), [], []
            for i, (api, rtsp, names, pubs) in enumerate(groups):
                selected = connect(client, url, items[i*4:i*4+4], names, api, rtsp, already=channels)
                channels.update(selected.values())
                lanes.append(set(selected.values()))
                senders.extend(pubs)
            assert len(channels) == 8
            env = dict(os.environ, GA_VIDEO_WATCH_READERS='4', GA_STORAGE_DIR=str(settings().storage_dir))
            args = [sys.executable, '-u', '-m', 'generic_agents.industry_video_node', '--workspace', wid, '--local']
            pin = subprocess.check_output([*args, '--prepare'], env=env, timeout=15, text=True).strip()
            assert re.fullmatch('[0-9a-f]{64}',pin)
            args += ['--volume', pin]
            with ExitStack() as stack:
                deadline = time.monotonic()+70
                workers, expected = {}, {}
                for i, (api, rtsp, _, _) in enumerate(groups):
                    scoped = dict(env, GA_MEDIA_ALLOWED_ORIGINS=api+','+rtsp)
                    reader = _launch(stack, args, scoped, [tmp_path/f'worker-{i}'], deadline)
                    workers.update(reader)
                    expected[next(iter(reader))] = lanes[i]
                procs = [*workers.values(), *senders]
                active = _wait(procs, deadline, lambda: _in_progress(wid, workers, channels))
                for key, batch in active.items():
                    assert {t.channel_id for _,t in batch} == expected[key]
                    assert all(t.data['receipt']['request']['seconds'] == 60 for _,t in batch)
                receipts = {w:t.id for group in active.values() for w,t in group}

                def spans():
                    with Session(engine()) as db:
                        watches = list(db.scalars(select(Watch).where(
                            Watch.workspace_id == wid, Watch.id.in_(receipts.keys()))))
                        assert len(watches) == 8
                        lengths = []
                        for w in watches:
                            capture = w.data['capture']
                            assert capture['receipt'] == receipts[w.id] == w.data['receipt']
                            lengths.append((datetime.fromisoformat(capture['last']) -
                                            datetime.fromisoformat(capture['first'])).total_seconds())
                        return lengths if min(lengths) >= 16 else None

                measured = _wait(procs, deadline, spans)
                stopped = min(lanes[0])
                stop(client, endpoint, stopped)
                with Session(engine()) as db:
                    cutoff = clock(db)

                def continued():
                    rows = _ok(client.get(endpoint))['rows']
                    off, = [r for r in rows if r['channel_id'] == stopped]
                    assert not off['active'] and not off['current'] and not off['coverage']
                    return len([r for r in rows if r['current'] and r['last_received'] and
                                datetime.fromisoformat(r['last_received']) > cutoff]) == 7
                _wait(procs, deadline, continued)
            engine().dispose()
            rows = _ok(client.get(endpoint))['rows']
            enabled = [r for r in rows if r['current']]
            assert len(enabled) == 7 and all(r['coverage']['today']['elapsed_ms'] >= 16000 for r in enabled)
            with Session(engine()) as db:
                assert not db.scalar(select(Ticket.id).where(
                    Ticket.workspace_id == wid, Ticket.channel_id == stopped, Ticket.created_at > cutoff))
            for row in enabled:
                stop(client, endpoint, row['channel_id'])
            print(f'Two gateways, 4+4 cameras, same receipts for {min(measured):.2f}–{max(measured):.2f}s, '
                  'one stopped, seven still receiving')
