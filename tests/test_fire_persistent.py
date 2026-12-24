"""Long reads must keep proving access, even with an immutable 15-minute ceiling."""
from contextlib import ExitStack
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from generic_agents import industry_video as video, industry_video_worker as worker
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.media_monitor import clock
from generic_agents.models import Audit, Observation, VideoReadReservation as Ticket
from generic_agents.video_read_boundary import checked
from tests import test_fire_rtsp_duty as wire
from tests.test_fire_continuous_watch import picture
from tests.test_fire_gateway_burst import devices
from tests.test_fire_node_recovery import _launch
from tests.test_fire_watch_fleet import populate
from tests.test_industry_video import _station, station  # noqa: F401
from tests.test_setup_trial import _ok


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') != 'full-window', reason='One real 15-minute loopback read')
def test_hard_limit_issues_a_new_ticket(client, account, monkeypatch, tmp_path):
    url_db = make_url(os.environ['GA_DATABASE_URL'])
    assert url_db.host == '127.0.0.1' and url_db.database.startswith('ga_test_') and engine().url == url_db
    clip = wire.sources((Path(os.environ['GA_FIRE_TEMPORAL']) / 'FIRESENSE').resolve(), True)[5]
    folder = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    folder.mkdir(mode=0o700, exist_ok=False)
    for wid, url, _, change, _ in _station(client, account):
        _ok(change('stop'))
        subject = next(devices(client, url))[0]
        with ExitStack() as stack:
            api, rtsp, names, pubs = wire.gateway(stack, [clip], tmp_path)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', api+','+rtsp)
            monkeypatch.setattr(settings(), 'media_allowed_origins', api+','+rtsp)
            channel = wire.connect(client, url, [subject], names, api, rtsp, keep_open=True)[subject]
            env = dict(os.environ, GA_VIDEO_WATCH_READERS='4', GA_STORAGE_DIR=str(settings().storage_dir))
            args = [sys.executable, '-u', '-m', 'generic_agents.industry_video_node', '--workspace', wid, '--local']
            pin = subprocess.check_output([*args, '--prepare'], env=env, timeout=15, text=True).strip()
            deadline = time.monotonic()+945
            readers = _launch(stack, [*args, '--volume', pin], env, [tmp_path/'worker'], deadline)
            progress = []
            while time.monotonic() < deadline:
                assert all(p.poll() is None for p in [*pubs, *readers.values()])
                with Session(engine()) as db:
                    row = db.scalars(select(Watch).filter_by(workspace_id=wid, enabled=True)).one()
                    assert row.channel_id == channel and not row.data.get('issue')
                    assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid, action='industry.video.interrupted'))
                    tickets = db.scalars(select(Ticket).filter_by(workspace_id=wid).order_by(Ticket.created_at)).all()
                    assert len(tickets) <= 2
                    for t in tickets:
                        assert checked(t).data['receipt']['request']['seconds'] == 900
                        assert t.channel_id == channel and t.data['reader'] in readers
                    active = row.data.get('capture')
                    if active and row.data['lease']:
                        until = row.data['stream_until']
                        assert until <= (tickets[-1].created_at+timedelta(seconds=900)).timestamp()
                        remaining = until-clock(db).timestamp()
                        assert remaining <= 12
                        assert active['receipt'] == tickets[-1].id
                        if len(tickets) == 2:
                            break
                        totals = list(row.data['coverage']['totals'].values())
                        assert sum(active.get('unverified_ms', {}).values()) == sum(v[3] for v in totals)
                        progress.append(dict(samples=active['samples'], remaining=round(remaining,3),
                                             clear_ms=sum(v[0] for v in totals),
                                             unverified_ms=sum(v[3] for v in totals),
                                             batch=row.data['segment_batch'],
                                             lag=round((clock(db)-datetime.fromisoformat(active['last'])).total_seconds(),3)))
                        (folder/'progress.json').write_text(json.dumps(progress, allow_nan=False))
                time.sleep(2)
            else:
                pytest.fail('No frames from the next read')
            first, second = tickets
            assert second.created_at >= first.created_at+timedelta(seconds=900)
            with Session(engine()) as db:
                prior = db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.video.captured')).one().data
                assert prior['receipt'] == first.id
                start, end = (datetime.fromisoformat(prior[k]) for k in ('first','last'))
                assert first.created_at <= start < end < first.created_at+timedelta(seconds=900)
                assert (end-start).total_seconds() > 890
                current = datetime.fromisoformat(active['first'])
                assert current >= second.created_at
                totals = list(row.data['coverage']['totals'].values())
                causes = [read.get('unverified_ms', {}) for read in (prior, active)]
                assert sum(sum(r.values()) for r in causes) == sum(v[3] for v in totals)
                report = dict(clip=clip.name, manifest=wire.MANIFEST, frames=prior['samples'],
                              missing=prior['missing'], gaps=prior['gaps'], resets=prior['resets'],
                              span=(end-start).total_seconds(), handoff=(current-end).total_seconds(),
                              interval=(second.created_at-first.created_at).total_seconds(),
                              coverage=totals, unverified_by_read=causes,
                              second_span=(datetime.fromisoformat(active['last'])-current).total_seconds())
            wire.stop(client, url+'/video-watch', channel)
            with Session(engine()) as db:
                cutoff = clock(db)
            time.sleep(3)
        engine().dispose()
        with Session(engine()) as db:
            assert not db.scalar(select(Watch.id).filter_by(workspace_id=wid, enabled=True))
            assert not db.scalar(select(Observation.id).filter_by(workspace_id=wid).where(Observation.created_at > cutoff))
            assert len(db.scalars(select(Ticket).filter_by(workspace_id=wid)).all()) == 2
        (folder/'result.json').write_text(json.dumps(report, allow_nan=False))


def _enable(client, station):
    wid, url, current, change, _ = station
    _ok(change('stop'))
    row = current()
    choice = row['channels'][0]
    command = dict(action='start', continuous=True, keep_open=True, channel_id=choice['id'],
                   **{k:row[k] for k in ('version', 'grant_id', 'grant_version')})
    assert choice['continuous_seconds'] == 60 and choice['keep_open']['seconds'] == 900
    for permit in ('continuous_consent', 'history_consent', 'duty_consent'):
        assert choice['keep_open'][permit] != choice[permit]
        flags = dict(retain_before=permit != 'continuous_consent', duty_before=permit == 'duty_consent')
        assert client.put(url+'/video-watch', json=dict(command, **flags, monitoring_consent=choice[permit])).status_code == 409
    command['monitoring_consent'] = choice['keep_open']['continuous_consent']
    for invalid, code in [(dict(keep_open=False),409), (dict(keep_open=1),422), (dict(continuous=False),409)]:
        assert client.put(url+'/video-watch', json=dict(command, **invalid)).status_code == code
    _ok(client.put(url+'/video-watch', json=command))
    assert current()['keep_open'] and current()['continuous_seconds'] == 900
    return wid


def test_ceiling_is_an_explicit_part_of_authority():
    assert not video._allows_connection({})
    for limit in (0, True, 60, 899, 900., '900'):
        assert not video._allows_connection(dict(max_read_seconds=limit))
    for limit in (None, 900, 1800):
        assert video._allows_connection(dict(max_read_seconds=limit))


def test_first_and_last_alarm_across_split_batches(client, station, monkeypatch):
    from generic_agents.fire_notice import authorized_frame, marker
    from generic_agents.industry_observation import IndustryObservationGrant as Grant
    wid = _enable(client, station)
    seen = []

    def read(gateway, channel, deadline, permit, submit, *, connection):
        permit()
        assert time.monotonic() + 885 < deadline <= time.monotonic() + 900
        assert 0 < connection.deadline - time.monotonic() <= 12
        assert station[2]()['connection_seconds'] == 900
        with Session(engine()) as db:
            row = db.scalars(select(Watch).filter_by(workspace_id=wid)).one()
            ticket = checked(db.scalars(select(Ticket).filter_by(workspace_id=wid)).one())
            proof = ticket.data['receipt']['authority']
            grant = db.get(Grant, row.grant_id)
            def allowed(seconds, serial):
                frame = dict(segment_batch=serial, alarm_watch=marker(row, grant))
                return authorized_frame(row, grant, proof, ticket.created_at+timedelta(seconds=seconds), ticket, frame)
            assert all(allowed(899, i) for i in [721, 722, 898, 3400])
            assert not any(allowed(899, i) for i in [True, 0, -1, 3601])
            assert allowed(0, 1) and not allowed(-1, 1) and not allowed(900, 900)
            row.data = {**row.data, 'continuous_seconds':60, 'keep_open':False}
            assert not allowed(25, 5)
        seen.append(channel.id)
        submit(picture('green'))
    monkeypatch.setattr(worker,'read_segment',read)
    assert worker.watch_once(wid, yield_at=time.monotonic()+55)
    assert seen == [station[2]()['channel_id']] and not station[2]()['issue']


@pytest.mark.parametrize('fault', ['stop', 'replaced', 'stale', 'overload'])
def test_long_read_cannot_outlive_its_grant_or_starve_waiting_devices(client, station, monkeypatch, fault):
    wid = _enable(client, station)
    monkeypatch.setattr(settings(), 'video_watch_readers', 4)
    seen = []
    def read(gw, ch, deadline, permit, submit, *, connection):
        permit()
        opened = connection.deadline
        assert connection.refresh() == opened
        if fault == 'overload':
            populate(wid, 6)
        elif fault == 'stop':
            _ok(station[3]('stop'))
        elif fault == 'replaced':
            with Session(engine()) as db, db.begin():
                row = db.scalars(select(Watch).filter_by(workspace_id=wid)).one()
                row.data = dict(row.data, receipt=None)
        # Move only the local, conservative cutoff earlier to force a recheck.
        connection.deadline = time.monotonic() + (-1 if fault=='stale' else 5)
        error = {'stale':TimeoutError, 'overload':worker._YieldConnection}.get(fault, HTTPException)
        try:
            connection.refresh()
        except error:
            seen.append(True)
            raise
        pytest.fail('Expired or changed watch was extended')

    monkeypatch.setattr(worker, 'read_segment', read)
    assert worker.watch_once(wid, yield_at=time.monotonic()+55) and seen == [True]
    with Session(engine()) as db:
        ticket = db.scalars(select(Ticket).filter_by(workspace_id=wid)).one()
        assert checked(ticket).data['receipt']['request']['seconds'] == 900
        row = db.scalars(select(Watch).filter_by(workspace_id=wid,channel_id=ticket.channel_id)).one()
        assert not row.data.get('lease') and not row.data.get('latest')
        if fault == 'overload':
            assert worker._duration(db,row,persistent=True) == 12 and not row.data.get('issue')
        if fault == 'stop':
            assert not row.enabled and not ticket.data.get('closing_watch')


def test_one_shot_never_occupies_a_long_slot(client, station, monkeypatch):
    wid = _enable(client, station)
    seen = []
    def read(gateway, channel, deadline, permit, submit):
        permit()
        assert station[2]()['connection_seconds'] == 60
        assert time.monotonic() < deadline <= time.monotonic()+60
        seen.append(channel.id)
        submit(picture('green'))
    monkeypatch.setattr(worker,'read_segment',read)
    assert worker.watch_once(wid) and seen == [station[2]()['channel_id']]
    assert not station[2]()['issue']


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') != 'long-failover', reason='Kill an isolated RTSP reader')
def test_frozen_node_disconnects_before_another_node_takes_over(client, account, monkeypatch, tmp_path):
    import httpx
    import signal
    from tests.test_fire_node_recovery import _wait
    from tests.test_fire_parallel_delivery import _sampling
    url_db = make_url(os.environ['GA_DATABASE_URL'])
    assert url_db.host == '127.0.0.1' and url_db.database.startswith('ga_test_') and engine().url == url_db
    clips = wire.sources((Path(os.environ['GA_FIRE_TEMPORAL']) / 'FIRESENSE').resolve(), True)[:4]
    folder = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    folder.mkdir(mode=0o700,exist_ok=False)
    for wid, url, _, change, _ in _station(client, account):
        _ok(change('stop'))
        subjects = list(dict(devices(client, url, count=4)))
        with ExitStack() as stack:
            api, rtsp, names, pubs = wire.gateway(stack, clips, tmp_path)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', api+','+rtsp)
            monkeypatch.setattr(settings(), 'media_allowed_origins', api+','+rtsp)
            channels = set(wire.connect(client, url, subjects, names, api, rtsp, keep_open=True).values())
            assert len(channels) == 4
            env = dict(os.environ, GA_VIDEO_WATCH_READERS='4', GA_STORAGE_DIR=str(settings().storage_dir))
            args = [sys.executable, '-u', '-m', 'generic_agents.industry_video_node', '--workspace', wid, '--local']
            pin = subprocess.check_output([*args, '--prepare'], env=env, timeout=15, text=True).strip()
            args += ['--volume', pin]
            deadline = time.monotonic()+100
            relay = stack.enter_context(httpx.Client(base_url=api, timeout=2, trust_env=False))
            def connected():
                paths = relay.get('/v3/paths/list').raise_for_status().json()['items']
                assert set(names) == {r['name'] for r in paths}
                return sorted(len(r['readers']) for r in paths)
            owner, = _launch(stack, args, env, [tmp_path/'first'], deadline).items()
            identity, proc = owner
            expected = dict.fromkeys(channels, identity)
            initial = _wait([proc,*pubs], deadline, lambda: _sampling(wid, expected, 900))
            time.sleep(13)
            current = _sampling(wid, expected, 900)
            assert all(current[c]['receipt']==initial[c]['receipt'] and current[c]['samples']>initial[c]['samples']
                       for c in channels)
            assert connected() == [1]*4
            # Suspend only our reader process. Its subprocesses must independently stop,
            # even if the host process can no longer query permissions or close a socket.
            proc.send_signal(signal.SIGSTOP)
            try:
                with Session(engine()) as db:
                    suspended = clock(db)
                _wait([proc,*pubs],time.monotonic()+14,lambda: connected()==[0]*4)
                with Session(engine()) as db:
                    disconnected = clock(db)
                    leases = {w.channel_id:w.data['stream_until'] for w in db.scalars(
                        select(Watch).filter_by(workspace_id=wid, enabled=True))}
                    assert set(leases)==channels and max(leases.values()) <= suspended.timestamp()+12.25
            finally:
                proc.kill()
                assert proc.wait(timeout=5)<0
            interrupted = _ok(client.get(url+'/video-watch'))['rows']
            assert {r['channel_id'] for r in interrupted if r['issue']=='视频中断，等待重新连接'}==channels
            replacement = _launch(stack, args, env, [tmp_path/'second'], deadline)
            new = dict.fromkeys(channels, next(iter(replacement)))
            restored = _wait([*replacement.values(),*pubs],deadline,lambda: _sampling(wid,new,900))
            assert connected() == [1]*4
            recovery = []
            with Session(engine()) as db:
                for ch in channels:
                    ticket = checked(db.get(Ticket,restored[ch]['receipt']))
                    assert ticket.created_at.timestamp() >= leases[ch]
                    assert ticket.id != current[ch]['receipt']
                    first = datetime.fromisoformat(restored[ch]['first'])
                    recovery.append((first-suspended).total_seconds())
            for ch in channels:
                wire.stop(client,url+'/video-watch',ch)
            _wait([*replacement.values(),*pubs],time.monotonic()+5,lambda: connected()==[0]*4)
            with Session(engine()) as db:
                assert not db.scalar(select(Watch.id).filter_by(workspace_id=wid,enabled=True))
                assert len(db.scalars(select(Ticket).filter_by(workspace_id=wid)).all())==8
            (folder/'recovery.json').write_text(json.dumps(dict(recovery=sorted(recovery),
                disconnect=(disconnected-suspended).total_seconds(), cameras=len(channels)),allow_nan=False))


def test_one_frame_publish_excludes_concurrent_duplicate(client, station, monkeypatch):
    wid = _enable(client, station)
    seen = []
    original = worker._reported

    def check(db, principal, hashes):
        hashes = list(hashes)
        with Session(engine()) as other, other.begin():
            seen.append(worker.lock_photos(other, principal, hashes, wait=False))
        return original(db, principal, hashes)

    def deliver(gw, channel, deadline, permit, submit, *, connection):
        permit()
        submit(picture('blue'))

    monkeypatch.setattr(worker, '_reported', check)
    monkeypatch.setattr(worker, 'read_segment', deliver)
    assert worker.watch_once(wid, yield_at=time.monotonic()+55)
    assert seen == [False] and not station[2]()['issue']
    with Session(engine()) as db:
        assert db.scalar(select(Observation.id).filter_by(workspace_id=wid))
