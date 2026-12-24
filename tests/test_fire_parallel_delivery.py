"""Two real RTSP readers and an idle duty screen, confined to an ephemeral workspace."""
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_observation import IndustryObservationGrant as Grant
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.media_monitor import clock
from generic_agents.models import Audit, MediaChannel, MediaGateway, Observation, VideoReadReservation as Ticket
from generic_agents.video_read_boundary import checked
from tests import test_fire_rtsp_duty as wire
from tests.test_fire_alert_arrival_browser import _duty_browser
from tests.test_fire_gateway_burst import devices, runner
from tests.test_fire_node_recovery import _launch, _wait
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


def _sampling(wid, expected, duration=30, *, labels=None, folder=None):
    with Session(engine()) as db:
        if labels is not None:
            # Per-receipt causes and the whole watch ledger have different
            # scopes after a reconnect. Record the original break immediately.
            stops = db.execute(select(Watch.channel_id, Audit.data)
                               .join(Audit, Audit.object_id == Watch.id)
                               .where(Watch.workspace_id == wid, Audit.workspace_id == wid,
                                      Audit.action == 'industry.video.interrupted',
                                      Watch.channel_id.in_(tuple(labels)))).all()
            if stops:
                failures = [dict(**labels[channel], stage=info['stage'], error=info['error'],
                                 reason=info.get('reason'), samples=(info.get('capture') or {}).get('samples'))
                            for channel, info in stops]
                (folder/'interrupted.json').write_text(json.dumps(failures, allow_nan=False))
                pytest.fail('Continuous read interrupted, see interrupted.json')
        rows = db.execute(select(Watch, Ticket).join(Ticket, Ticket.id == Watch.data['receipt'].as_string())
                          .where(Watch.workspace_id == wid, Ticket.workspace_id == wid, Watch.enabled)).all()
        now = clock(db)
        active = {}
        for row, ticket in rows:
            info = row.data.get('capture') or {}
            if not row.data.get('lease') or (row.data.get('stream_until') or 0) <= now.timestamp():
                return None
            if info.get('receipt') != ticket.id or not info.get('samples'):
                return None
            assert ticket.channel_id == row.channel_id and ticket.source_key == row.data['endpoint']
            assert ticket.data['reader'] == expected[row.channel_id]
            assert ticket.data['receipt']['request']['seconds'] == duration
            assert checked(ticket).created_at <= datetime.fromisoformat(info['first'])
            active[row.channel_id] = info
        return active if active.keys() == expected.keys() else None


def _stream_labels(clips, pairs, channels, subjects, bindings, verified_inputs=None):
    # Source order is fixed before any reader starts. Never infer a camera from
    # a set, the DB result order or which reader happened to capture first.
    assert tuple(channels) == tuple(subjects)
    assert len(channels) == len(set(channels.values())) == len(bindings) == len(pairs)*len(clips)
    assert len({s['source_id'] for s in subjects.values()}) == len(channels)
    labels = {}
    for lane, (subject, ch) in enumerate(channels.items(), 1):
        gateway, index = divmod(lane-1, len(clips))
        _, rtsp, names, publishers = pairs[gateway]
        args = publishers[index].args
        actual = Path(args[args.index('-i')+1])
        assert (verified_inputs or {}).get(actual, actual) == clips[index]
        assert args[-1] == rtsp+'/'+names[index]
        source = subjects[subject]
        assert bindings[ch] == (source['source_id'], source['entity_id'], rtsp, names[index])
        labels[ch] = dict(lane=lane, gateway=gateway+1, clip=clips[index].name)
    return labels


def _bindings(wid):
    with Session(engine()) as db:
        rows = db.execute(select(Watch.channel_id, Grant.source_id, Grant.entity_id,
                                 MediaGateway.data['rtsp_origin'].as_string(), MediaChannel.path)
                          .select_from(Watch).join(Grant, Watch.grant_id == Grant.id)
                          .join(MediaChannel, Watch.channel_id == MediaChannel.id)
                          .join(MediaGateway, MediaChannel.gateway_id == MediaGateway.id)
                          .where(Watch.enabled, Watch.workspace_id == wid, Grant.workspace_id == wid,
                                 MediaChannel.workspace_id == wid, MediaGateway.workspace_id == wid)).all()
        bindings = {row[0]:tuple(row[1:]) for row in rows}
        assert len(bindings) == len(rows)
        return bindings


def _delivery(wid, channels, subjects, began, labels):
    traces = wire.records(wid, channels, subjects, began)
    for trace, ch in zip(traces, channels.values(), strict=True):
        trace.update(labels[ch])
        for alarm in trace['alarms']:
            alarm.update(labels[ch])
    opened = [a for t in traces for a in t['alarms'] if a['new']]
    return traces, opened


def test_parallel_source_mapping_rejects_crossed_paths_and_reordered_reads(monkeypatch):
    from types import SimpleNamespace

    clips = [Path('smoke.avi'), Path('clear.avi')]
    pairs, subjects, channels, bindings = [], {}, {}, {}
    for gateway in ('first', 'second'):
        names, publishers = [], []
        for index, clip in enumerate(clips):
            path = f'camera-{index}'
            subject = gateway + path
            channel = 'channel-' + subject
            names.append(path)
            publishers.append(SimpleNamespace(args=['-i', str(clip), gateway+'/'+path]))
            subjects[subject] = dict(source_id=subject, entity_id=path)
            channels[subject] = channel
            bindings[channel] = (subject, path, gateway, path)
        pairs.append((None, gateway, names, publishers))
    shuffled = dict(reversed(list(bindings.items())))
    labels = _stream_labels(clips, pairs, channels, subjects, shuffled)
    with monkeypatch.context() as temporary:
        temporary.setattr(pairs[0][3][1], 'args', ['-i', 'clocked.mkv', 'first/camera-1'])
        with pytest.raises(AssertionError):
            _stream_labels(clips, pairs, channels, subjects, shuffled)
        remux = {Path('clocked.mkv'): clips[1]}
        assert _stream_labels(clips, pairs, channels, subjects, shuffled, remux) == labels
    assert tuple(labels) == tuple(channels.values())
    assert list(labels.values())[2] == dict(lane=3, gateway=2, clip='smoke.avi')
    monkeypatch.setattr(wire, 'records', lambda *_: [dict(alarms=[dict(new=True)]) for _ in labels])
    traces, alarms = _delivery(None, channels, subjects, None, labels)
    for trace, alarm, label in zip(traces, alarms, labels.values(), strict=True):
        assert all(trace[k] == alarm[k] == v for k, v in label.items())
    with pytest.raises(AssertionError):
        _long_read(None, shuffled, None, None, labels)
    with pytest.raises(AssertionError):
        _stream_labels(clips[::-1], pairs, channels, subjects, bindings)
    with pytest.raises(AssertionError):
        _stream_labels(clips, pairs, channels, subjects, dict(zip(bindings, shuffled.values(), strict=True)))


def test_interruption_report_is_scoped_and_precedes_coverage(client, account, monkeypatch, tmp_path):
    from generic_agents import industry_video as video
    from generic_agents import industry_video_worker as worker

    def backlog(*args):
        raise TimeoutError('Processing queue full')

    monkeypatch.setattr(video, 'models', lambda: ['a'*64, 'b'*64])
    monkeypatch.setattr(worker, 'models', video.models)
    monkeypatch.setattr(worker, 'capture', backlog)
    for wid, _, current, _, _ in _station(client, account):
        channel = current()['channels'][0]['id']
        label = dict(lane=3, gateway=2, clip='road.avi')
        labels = {channel: label}
        assert _sampling(wid, labels, labels=labels, folder=tmp_path) is None
        assert worker.watch_once(wid)
        with pytest.raises(pytest.fail.Exception, match='Continuous read interrupted'):
            _sampling(wid, labels, labels=labels, folder=tmp_path)
        failure, = json.loads((tmp_path/'interrupted.json').read_text())
        assert failure == dict(label, stage='capture', error='TimeoutError',
                               reason='capture_backlog', samples=None)


def _continuity_issue(data, previous, now):
    """Expose the first unusable interval even before a failed reader drains."""
    active = data.get('capture') or {}
    if not data.get('lease'):
        return 'closed'
    if (data.get('stream_until') or 0) <= now:
        return 'permit_expired'
    if active.get('receipt') != previous['receipt'] or data.get('receipt') != previous['receipt']:
        return 'replaced'
    if not active.get('samples'):
        return 'no_samples'


def test_gap_before_interruption_audit_is_not_treated_as_an_active_read():
    read = dict(receipt='previous', samples=8)
    data = dict(lease='one', capture=read, receipt='previous', stream_until=12.)
    assert _continuity_issue(data, read, 11.) is None
    assert _continuity_issue(data, read, 12.) == 'permit_expired'
    assert _continuity_issue(dict(data, lease=None), read, 11.) == 'closed'
    assert _continuity_issue(dict(data, receipt='new'), read, 11.) == 'replaced'
    assert _continuity_issue(dict(data, capture=dict(read, samples=0)), read, 11.) == 'no_samples'


def _long_read(wid, expected, first, folder, labels):
    assert tuple(expected) == tuple(labels)
    active = _sampling(wid, expected, 900, labels=labels, folder=folder)
    with Session(engine()) as db:
        cameras = {r.channel_id:r for r in db.scalars(select(Watch).filter_by(workspace_id=wid, enabled=True))}
        now = clock(db).timestamp()
        assert set(cameras) == set(expected)
        failures = []
        for ch, camera in cameras.items():
            reason = _continuity_issue(camera.data, first[ch], now)
            if reason:
                failures.append(dict(**labels[ch], reason=reason,
                                     samples=(camera.data.get('capture') or {}).get('samples')))
        if failures:
            (folder/'gap.json').write_text(json.dumps(failures, allow_nan=False))
            pytest.fail('Camera continuity lost, see gap.json')
        assert active and all(active[ch]['receipt'] == first[ch]['receipt'] for ch in expected)
        progress = []
        for ch in expected:
            data = cameras[ch].data
            info = data['capture']
            assert info['receipt'] == first[ch]['receipt']
            assert sum(info.get('unverified_ms',{}).values()) == sum(v[3] for v in data['coverage']['totals'].values())
            by_day = data['coverage'].get('reasons', {})
            assert sum((Counter(day) for day in by_day.values()),Counter()) == info.get('unverified_ms',{})
            for day, amounts in data['coverage']['totals'].items():
                assert sum(by_day.get(day,{}).values())==amounts[3]
            span = (datetime.fromisoformat(info['last']) - datetime.fromisoformat(info['first'])).total_seconds()
            assert 0 < data['stream_until'] - now <= 12
            ticks = (info['first_pts_us'], info['last_pts_us'])
            skew = None if None in ticks else round(span * 1000 - (ticks[1] - ticks[0]) / 1000)
            progress.append(dict(**labels[ch], span=span, skew_ms=skew, samples=info['samples'], missing=info['missing'], gaps=info['gaps'],
                                 reasons=info.get('unverified_ms', {}), adjacent=info.get('adjacent', {}),
                                 resets=info['resets'], coverage=list(data['coverage']['totals'].values())))
        (folder/'coverage.json').write_text(json.dumps(progress, allow_nan=False))
        return min(r['span'] for r in progress) >= 90


def _camera_inputs(clips, folder, verified_inputs):
    """Build once before either gateway starts. Keep original exposure times."""
    archive = os.getenv('GA_FIRE_ENCODED_ARCHIVE')
    if not archive:
        return clips, False
    from scripts.fire_wire_probe import encode
    directory = folder/'camera-input'
    directory.mkdir(mode=0o700)
    sources = []
    for i, clip in enumerate(clips):
        path = directory/f'stream-{i}.mkv'
        encode(os.environ['GA_FIRE_ENCODER'], clip, path)
        sources.append(path)
    subprocess.run([os.environ['GA_VIDEO_DECODER_PYTHON'], '-m', 'tests.fire_camera_input',
                    archive, directory, *clips], timeout=180, check=True)
    verified_inputs.update(zip(sources, clips, strict=True))
    return sources, True


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') not in ('parallel','persistent'), reason='Opt in to sixteen loopback streams')
def test_simultaneous_readers_to_duty_desk(client, account, monkeypatch, tmp_path):
    persistent = os.getenv('GA_FIRE_RTSP_TRIAL') == 'persistent'
    duration = 900 if persistent else 30
    db_url = make_url(os.environ['GA_DATABASE_URL'])
    assert db_url.host == '127.0.0.1' and db_url.database.startswith('ga_test_') and engine().url == db_url
    clips = wire.sources((Path(os.environ['GA_FIRE_TEMPORAL']) / 'FIRESENSE').resolve(), True)
    assert len(clips) == 8
    folder = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    folder.mkdir(mode=0o700, exist_ok=False)
    for station in _station(client, account):
        wid, url, _, change, _ = station
        _ok(change('stop'))
        endpoint = url + '/video-watch'
        subjects = dict(devices(client, url, count=16))
        assert len(subjects) == 16
        with ExitStack() as media:
            pairs, verified_inputs = [], {}
            feeds, encoded = _camera_inputs(clips, folder, verified_inputs)
            for i in range(2):
                path = tmp_path / f'gateway-{i}'
                path.mkdir()
                pairs.append(wire.gateway(media, feeds, path, verified_inputs=verified_inputs,
                                          passthrough=encoded))
            origins = ','.join(origin for pair in pairs for origin in pair[:2])
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', origins)
            monkeypatch.setattr(settings(), 'media_allowed_origins', origins)
            channels, lanes, senders = {}, [], []
            for i, (api, rtsp, names, pubs) in enumerate(pairs):
                selected = wire.connect(client, url, list(subjects)[8*i:8*i+8], names, api, rtsp,
                                        already=channels.values(), keep_open=persistent)
                channels.update(selected)
                lanes.append(tuple(selected.values()))
                senders.extend(pubs)
            assert len(set(channels.values())) == 16
            labels = _stream_labels(clips, pairs, channels, subjects, _bindings(wid), verified_inputs)
            env = dict(os.environ, GA_VIDEO_WATCH_READERS='8', GA_STORAGE_DIR=str(settings().storage_dir))
            if slots := os.getenv('GA_FIRE_READER_DB_SLOTS'):
                env.update(GA_DATABASE_POOL_SIZE=slots, GA_DATABASE_MAX_OVERFLOW='0')
            args = [sys.executable, '-u', '-m', 'generic_agents.industry_video_node', '--workspace', wid, '--local']
            pin = subprocess.check_output([*args, '--prepare'], env=env, timeout=15, text=True).strip()
            assert re.fullmatch('[0-9a-f]{64}', pin)
            with _duty_browser(client, account, station, monkeypatch, tmp_path, viewer=wire.__file__) as (_, browser):
                with ExitStack() as readers:
                    worker = readers.enter_context(runner(wid, tmp_path, dedicated_video=True))
                    deadline = time.monotonic() + (130 if persistent else 110)
                    with Session(engine()) as db:
                        began = clock(db)
                    expected, workers = {}, [browser, worker, *senders]
                    tracing = os.getenv('GA_FIRE_WIRE_TRACE') == '1'
                    if tracing:
                        assert encoded and not os.getenv('GA_FIRE_WATCH_COST')
                        args[args.index('generic_agents.industry_video_node')] = 'tests.fire_wire_capture'
                        (folder/'lanes.json').write_text(json.dumps(labels))
                    elif os.getenv('GA_FIRE_WATCH_COST') == '1':
                        args[args.index('generic_agents.industry_video_node')] = 'tests.fire_watch_cost'
                    for i, (api, rtsp, _, _) in enumerate(pairs):
                        if tracing:
                            env['GA_FIRE_TRACE_FILE'] = str(folder/f'committed-{i+1}.jsonl')
                        children = _launch(readers, [*args, '--volume', pin],
                                           dict(env, GA_MEDIA_ALLOWED_ORIGINS=api+','+rtsp),
                                           [tmp_path/f'worker-{i}'], deadline)
                        expected.update(dict.fromkeys(lanes[i], next(iter(children))))
                        workers.extend(children.values())
                    assert tuple(expected) == tuple(channels.values())
                    snapshot = _wait(workers, deadline, lambda: _sampling(
                        wid, expected, duration, labels=labels if persistent else None, folder=folder))
                    (folder/'running').write_text(str(len(snapshot)))

                    def two_turns():
                        traces, _ = _delivery(wid, channels, subjects, began, labels)
                        with Session(engine()) as db:
                            problems = db.scalars(select(Audit).filter_by(workspace_id=wid,
                                                  action='industry.video.interrupted')).all()
                            failures = [dict(stage=a.data['stage'], error=a.data['error'],
                                             reason=a.data.get('reason'),
                                             samples=(a.data.get('capture') or {}).get('samples'))
                                        for a in problems]
                        (folder/'progress.json').write_text(json.dumps(dict(traces=traces, failures=failures),
                                                                      allow_nan=False))
                        return traces if min(len(t['segments']) for t in traces) >= 2 else None

                    if persistent:
                        _wait(workers, deadline, lambda: _long_read(wid, expected, snapshot, folder, labels))
                    else:
                        _wait(workers, deadline, two_turns)
                    with Session(engine()) as db:
                        reservations = db.scalars(select(Ticket).filter_by(workspace_id=wid)).all()
                        if persistent:
                            assert len(reservations) == 16
                        else:
                            assert len(reservations) >= 32
                        for ticket in reservations:
                            assert ticket.data['reader'] == expected[ticket.channel_id]
                            assert checked(ticket).data['receipt']['request']['seconds'] == duration
                    for ch in channels.values():
                        wire.stop(client, endpoint, ch)
                    with Session(engine()) as db:
                        cutoff = clock(db)
                    assert not any(r['active'] for r in _ok(client.get(endpoint))['rows'])
                    time.sleep(4)
                    assert all(p.poll() is None for p in workers)
                engine().dispose()
                with Session(engine()) as db:
                    assert not db.scalar(select(Watch.id).filter_by(workspace_id=wid, enabled=True))
                    assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid,
                                                                  action='industry.video.interrupted'))
                    if tracing:
                        created = {a.data['signal_id'] for a in db.scalars(select(Audit).filter_by(
                            workspace_id=wid, action='industry.alert.created'))}
                        alarms = {a.signal_id for a in db.scalars(select(wire.IndustryAlarm).filter_by(workspace_id=wid))}
                        events = [dict(receipt=a.data['receipt'], sequence=a.data['segment_batch'],
                                       clock=a.data['media_clock'], alarm=a.object_id in alarms,
                                       new=a.object_id in created, adjacent=a.data.get('adjacent'))
                                  for a in db.scalars(select(Audit).filter_by(
                                      workspace_id=wid, action='industry.video.frame'))]
                        (folder/'events.json').write_text(json.dumps(events, allow_nan=False))
                    for model in (Observation, Ticket):
                        assert not db.scalar(select(model.id).filter_by(workspace_id=wid).where(model.created_at > cutoff))
                end = time.monotonic()+30
                while True:
                    traces, opened = _delivery(wid, channels, subjects, began, labels)
                    if (opened and all(a['shown'] is not None for a in opened)) or time.monotonic() >= end:
                        break
                    time.sleep(.5)
                (folder/'delivery.json').write_text(json.dumps(dict(traces=traces, readers=2, streams=len(snapshot),
                    provider=os.environ['GA_SMOKE_PROVIDER'], preencoded=encoded,
                    clips=[p.name for p in clips], manifest=wire.MANIFEST, opened=len(opened),
                    displayed=sum(a['shown'] is not None for a in opened)), allow_nan=False))
                (tmp_path/'total').write_text(str(len(opened)))
                (tmp_path/'total').rename(tmp_path/'stop')
                if tracing:
                    from tests.fire_wire_trace import verify_parallel
                    matched = verify_parallel(folder,Path(os.environ['GA_FIRE_ENCODED_ARCHIVE']))
                    (folder/'matched.json').write_text(json.dumps(matched))
            (folder/'delivery.png').write_bytes((tmp_path/'delivery.png').read_bytes())
            assert opened and min(len(opened), 20) <= int((tmp_path/'visible').read_text()) <= len(opened)
            assert all(a['shown'] is not None and a['shown'] >= a['alarm'] for a in opened)
            if persistent:
                coverage = json.loads((folder/'coverage.json').read_text())
                for report, trace, label in zip(coverage, traces, labels.values(), strict=True):
                    assert all(report[key] == trace[key] == value for key, value in label.items())
                assert all(not t['issue'] and t['requests'] == 1 for t in traces)
                assert any(a['captured'] > 60 for t in traces for a in t['alarms'])
                continue
            assert all(not t['issue'] and len(t['segments']) >= 2 for t in traces)
            assert all(t['segments'][1]['first'] > t['segments'][0]['last'] for t in traces)
            assert all(s['last']-s['first'] > 24 for t in traces for s in t['segments'][:2])


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') != 'loss', reason='Terminate a loopback publisher')
def test_camera_loss_and_reconnect_survive_worker_restart(client, account, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Thread
    import uvicorn
    from generic_agents.api import app
    from generic_agents.industry_video_worker import watch_once
    from tests import test_fire_signal_browser as screen

    db_url = make_url(os.environ['GA_DATABASE_URL'])
    assert db_url.host == '127.0.0.1' and db_url.database.startswith('ga_test_') and engine().url == db_url
    clip = wire.sources((Path(os.environ['GA_FIRE_TEMPORAL']) / 'FIRESENSE').resolve(), True)[1]
    folder = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    folder.mkdir(mode=0o700, exist_ok=False)
    for wid, url, current, change, _ in _station(client, account):
        _ok(change('stop'))
        subject = next(devices(client, url))[0]
        with ExitStack() as stack:
            api, rtsp, names, pubs = wire.gateway(stack, [clip], tmp_path)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', api+','+rtsp)
            monkeypatch.setattr(settings(), 'media_allowed_origins', api+','+rtsp)
            channel = wire.connect(client, url, [subject], names, api, rtsp)[subject]
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                                   lifespan='off', access_log=False))
            thread = Thread(target=server.run, daemon=True)
            thread.start()
            stack.callback(thread.join, 5)
            stack.callback(setattr, server, 'should_exit', True)
            _wait([], time.monotonic()+6, lambda: server.started)
            site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', site)

            def inspect(phase):
                args = [site, wid, url.split('/')[-1], *account[:2], phase, str(folder/(phase+'.png'))]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], screen.__file__], input=json.dumps(args),
                               text=True, check=True, timeout=40)

            def events():
                with Session(engine()) as db:
                    return db.scalars(select(Audit).filter_by(workspace_id=wid)
                        .where(Audit.action.like('industry.video.signal.%')).order_by(Audit.created_at)).all()

            def steady():
                row = current()
                return row['streaming'] and row['last_received'] and not row['issue'] and row['latest']

            sender, = pubs
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(watch_once, wid)
                _wait([sender], time.monotonic()+22, steady)
                sender.terminate()
                sender.wait(timeout=5)
                assert future.result(timeout=18)
            engine().dispose()
            off = current()
            assert off['issue'] and not off['streaming'] and off['signal_lost_since']
            assert datetime.fromisoformat(off['last_received']) < datetime.fromisoformat(off['signal_lost_since'])
            assert [e.action for e in events()] == ['industry.video.signal.lost']
            inspect('offline')
            assert current()['last_received'] == off['last_received']
            source = wire.spawn(stack, sender.args, stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            time.sleep(2)
            with runner(wid, tmp_path) as restarted:
                _wait([source, restarted], time.monotonic()+46, lambda: len(events()) >= 2)
                engine().dispose()
                restored = current()
                assert restored['streaming'] and not restored['issue'] and not restored['signal_lost_since']
                assert not restored['latest'].get('signal_status')
                inspect('live')
                wire.stop(client, url+'/video-watch', channel)
                time.sleep(2)
            engine().dispose()
            lost, back = events()
            assert back.action == 'industry.video.signal.restored'
            assert lost.data['since'] == back.data['since'] == off['signal_lost_since']
            delay = (datetime.fromisoformat(back.data['confirmed']) - datetime.fromisoformat(lost.data['since']))
            assert delay.total_seconds() >= 2 and not current()['active']
            (folder/'recovery.json').write_text(json.dumps(dict(clip=clip.name, lost=1, restored=1,
                elapsed=delay.total_seconds(), last_picture_unchanged=True, stopped=True), allow_nan=False))
