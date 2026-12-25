"""Real parent/child deadline and pipe tests. No camera, database or model required."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import select
import signal
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from generic_agents import fire_connection_guard as control
from generic_agents import industry_video_segment as segment
from generic_agents import instance_live_video_runner as decoder


_PRELUDE = """
import json,os,sys,time
sys.path.insert(0,os.path.dirname(sys.argv[1]))
from instance_live_video_runner import guard_reader
guard_reader(json.loads(sys.stdin.buffer.readline()))
"""
_START = _PRELUDE + """
print('ready',flush=True)
time.sleep(30)
"""


@contextmanager
def _decoder(stop, hard):
    read, write = os.pipe()
    with os.fdopen(read, 'rb', buffering=0) as src, os.fdopen(write, 'wb', buffering=0) as dest:
        args = [sys.executable, '-I', '-u', '-B', '-c', _START, decoder.__file__]
        with subprocess.Popen(args, pass_fds=(read,), stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            src.close()
            try:
                data = dict(watch=True, segmented=True, media_clock=True, connection_fd=read,
                            parent_pid=os.getpid(), deadline=hard, stop_before=stop)
                child.stdin.write(json.dumps(data).encode()+b'\n')
                child.stdin.close()
                assert select.select([child.stdout], [], [], 2)[0]
                assert child.stdout.readline() == b'ready\n'
                yield child, dest
            finally:
                if child.poll() is None:
                    child.kill()


def test_decoder_has_its_own_short_cutoff_with_an_open_writer():
    started = time.monotonic()
    with _decoder(started+.6, started+899) as (child, _):
        assert child.wait(timeout=2) in (70, -signal.SIGALRM)
        assert time.monotonic() >= started+.58


def test_decoder_renews_through_first_slice_and_cannot_outlive_ticket():
    started = time.monotonic()
    with _decoder(started+.6, started+1.3) as (child, dest):
        dest.write(struct.pack('!d', started+1.3))
        time.sleep(.74)
        assert child.poll() is None
        assert child.wait(timeout=2) in (70, -signal.SIGALRM)
        assert time.monotonic() >= started+1.28


@pytest.mark.parametrize('kind', ['closed', 'partial', 'same', 'earlier', 'nan', 'hard', 'slice'])
def test_missing_or_malformed_control_message_stops_reading(kind):
    started = time.monotonic()
    with _decoder(started+6, started+(80 if kind == 'slice' else 8)) as (child, dest):
        if kind == 'closed':
            dest.close()
        elif kind == 'partial':
            dest.write(b'x')
        else:
            offset = {'same':6, 'earlier':5, 'nan':float('nan'), 'hard':10, 'slice':20}[kind]
            dest.write(struct.pack('!d', started+offset))
        assert child.wait(timeout=2) == 70


def test_standard_watch_cannot_opt_into_longer_deadline_without_pipe():
    for seconds in (61, 900):
        with pytest.raises(TimeoutError):
            decoder.guard_reader(dict(watch=True, parent_pid=os.getpid(), deadline=time.monotonic()+seconds))


def test_reject_extra_time_and_unapproved_modes_before_decoding():
    now = time.monotonic()
    with control.heartbeat(SimpleNamespace(deadline=now+8), now+60) as (pipe, _):
        args = dict(watch=True, parent_pid=os.getppid(), deadline=now+60, stop_before=now+8,
                    segmented=True, media_clock=True, connection_fd=pipe.fileno())
        for change in (dict(deadline=now+905), dict(stop_before=now+14), dict(stop_before=now-1)):
            with pytest.raises(TimeoutError):
                decoder.guard_reader({**args, **change})
        for change in (dict(connection_fd=0), dict(watch=False), dict(segmented=False),
                       dict(parent_pid=1), dict(media_clock=False), dict(picture_mode='same')):
            with pytest.raises(ValueError):
                decoder.guard_reader({**args, **change})
    with pytest.raises(ValueError):
        segment.read_segment(None, None, now+30, None, None, quality=object(), connection=object())


def test_late_commit_cannot_revive_expired_read(monkeypatch):
    clock = [10.]
    monkeypatch.setattr(control, 'time', SimpleNamespace(monotonic=lambda: clock[0]))

    def delayed():
        clock[0] = 15.
        return 24.

    with control.heartbeat(SimpleNamespace(deadline=15., refresh=delayed), 70.) as (pipe, pulse):
        with pytest.raises(TimeoutError):
            pulse.refresh()
        assert not select.select([pipe], [], [], 0)[0]
        assert pulse.until == 15.


def test_blocked_pipe_disallows_extension_and_unchanged_tick_writes_nothing():
    initial = time.monotonic()+5
    connection = SimpleNamespace(deadline=initial, refresh=lambda: initial)
    with control.heartbeat(connection, initial+60) as (pipe, pulse):
        assert not os.get_blocking(pulse.writer)
        pulse.refresh()
        assert not select.select([pipe], [], [], 0)[0]
        connection.refresh = lambda: initial+1
        with pytest.raises(BlockingIOError):
            while True:
                os.write(pulse.writer, b'1'*8)
        with pytest.raises(BlockingIOError):
            pulse.refresh()
        assert pulse.until == initial


def test_legacy_timer_still_fires_in_directly_loaded_runner():
    code = """
import os,runpy,sys,time
guard = runpy.run_path(sys.argv[1])['guard_reader']
guard(dict(watch=True, parent_pid=os.getppid(), deadline=time.monotonic()+.3))
print('ready', flush=True)
time.sleep(30)
"""
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(Path(decoder.__file__))],
                            capture_output=True, timeout=3)
    assert result.stdout == b'ready\n'
    assert result.returncode in (70, -signal.SIGALRM)


@pytest.mark.parametrize('mode', ['renew', 'early_final', 'revoked', 'bad_reply', 'stalled'])
def test_transport_rechecks_authority_before_extending_the_live_decoder(monkeypatch, mode):
    from generic_agents import config, media
    from generic_agents import instance_live_video  # noqa: F401
    from generic_agents import fire_media_clock, fire_adjacent  # noqa: F401

    # Only the camera input is replaced. Use the real OS pipes, child guard,
    # parent watchdog, ordered batches and shutdown on permission failure.
    body = _PRELUDE + """
import struct
for i in range(1, 300):
    os.write(1, struct.pack('>qIqI', i*60000, i|(1<<30), round(time.monotonic()*1e6), 5)
             + bytes([255, 216, i%200, 255, 217]))
    time.sleep(.06)
"""
    calls, frames, children = [], [], []
    popen = subprocess.Popen

    def spawn(cmd, **kw):
        child = popen([sys.executable, '-I', '-u', '-B', '-c', body, cmd[-1]], **kw)
        children.append(child)
        return child

    monkeypatch.setattr(config, 'settings', lambda: SimpleNamespace(video_watch_adjacent=False))
    monkeypatch.setattr(media, 'stream_url', lambda *a: 'unused')
    monkeypatch.setattr(segment, 'runtime', lambda: (None, sys.executable, None))
    monkeypatch.setattr(segment, 'subprocess', SimpleNamespace(Popen=spawn, PIPE=subprocess.PIPE,
                                                             DEVNULL=subprocess.DEVNULL))
    start = time.monotonic()
    hard = start+{'renew': 1.6, 'early_final': 1.9}.get(mode, 70)
    first = start+.9

    def check():
        calls.append('check')
        if mode == 'revoked' and len(calls) > 1:
            raise PermissionError()

    def extend():
        calls.append('refresh')
        if mode == 'bad_reply':
            return float('nan')
        if mode == 'stalled':
            time.sleep(.65)
            return start+10
        if mode == 'early_final':
            connection.final = True
            return start+1.6
        return hard

    permit = fire_media_clock.ReadPermit(check, hard, datetime.now(timezone.utc), start)
    connection = SimpleNamespace(deadline=first, refresh=extend, final=False)
    if mode in ('renew', 'early_final'):
        segment.read_segment(None, None, hard, permit, frames.extend, connection=connection)
        assert calls[:3] == ['check', 'check', 'refresh']
        assert any((at-permit.at).total_seconds() >= 1. for at, _ in frames)
        if mode == 'early_final':
            assert time.monotonic() < hard
    else:
        with pytest.raises(PermissionError if mode == 'revoked' else TimeoutError):
            segment.read_segment(None, None, hard, permit, frames.extend, connection=connection)
        if mode == 'revoked':
            assert calls == ['check', 'check']
        assert all((at-permit.at).total_seconds() < .95 for at, _ in frames)
    assert len(children) == 1 and children[0].poll() is not None
    assert time.monotonic()-start < 4
