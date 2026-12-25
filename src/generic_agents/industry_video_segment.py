"""Bounded, cancellable camera reads with a single ordered inference lane per feed."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import select
import subprocess
import threading
import time

from .industry_video_inference import runtime

_MAX_BATCH_WAIT = 1.5


def batches(proc, deadline, submit, *, clocked=False, adjacent=False, timestamp=None, interval_review=False,
            quality=None, pulse=None, opened_tick=None):
    """Watch the authority even while the camera stalls. Never silently skip a batch."""
    from .instance_live_video import _read_frame
    from .fire_media_clock import Capture
    from .fire_adjacent import CameraPipe
    reader = CameraPipe(adjacent,timestamp,interval_review=interval_review,quality=quality,
                        opened_tick=opened_tick) if clocked else None
    pending, batch = [], Capture() if clocked else []
    flush_at = deadline
    expiry = time.monotonic()+8
    total = 0
    def ordered(previous, frames):
        # Do not bridge over a failed authorization, inference or commit.
        if previous is not None:
            previous.result()
        submit(frames)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='watch-score') as scores:
        try:
            while time.monotonic() < deadline:
                while pending and pending[0].done():
                    pending[0].result()
                    pending.pop(0)
                tick = time.monotonic()
                if batch and (len(batch) == 5 or tick >= flush_at):
                    if len(pending) >= 5:
                        raise TimeoutError('Processing queue full')
                    pending.append(scores.submit(ordered, pending[-1] if pending else None, batch))
                    batch = Capture() if clocked else []
                    flush_at = deadline
                    continue
                seconds = min(expiry,deadline,flush_at) - tick
                if seconds <= 0:
                    if expiry < deadline:
                        raise TimeoutError('Silent camera')
                    break
                if not select.select([proc.stdout], [], [], min(seconds,.5))[0]:
                    continue
                try:
                    if clocked:
                        item = reader.read(proc.stdout)
                        if item is None:
                            continue
                        received, raw, stamp, earlier = item
                    else:
                        raw = _read_frame(proc, min(expiry,deadline))
                        received = datetime.now().astimezone()
                except (TimeoutError, EOFError):
                    if time.monotonic() >= deadline:
                        break
                    if pulse and time.monotonic() >= pulse.until:
                        # The last committed DB slice can end conservatively
                        # before the hard ticket limit. Only a reader EOF/timeout
                        # here is expected. Never swallow scoring/write errors.
                        if getattr(pulse.connection, 'final', False):
                            break
                        raise TimeoutError('Camera read permit expired') from None
                    raise
                if time.monotonic() >= deadline:
                    break
                expiry = time.monotonic()+8
                if not batch:
                    flush_at = min(deadline, time.monotonic()+_MAX_BATCH_WAIT)
                batch.append((received,raw))
                if clocked:
                    batch.media.append(stamp)
                    if reader.delivery is not None:
                        batch.deliveries.append(reader.delivery)
                        batch.lookback_deliveries.update(reader.lookback_deliveries)
                    if reader.interval:
                        batch.interval[stamp[1]] = reader.interval
                    if earlier:
                        batch.adjacent[stamp[1]] = earlier
                total += 1
            if not total:
                raise EOFError('No camera frames')
        finally:
            # Stop taking new frames before waiting for the last inference.
            # On a broken feed, already read frames still need a chance to
            # report an alarm. Each submission rechecks authority before write.
            if proc.poll() is None:
                proc.kill()
            for future in pending:
                future.result()
            if batch:
                # Valid frames collected before a stall, EOF or overload
                # are still eligible. submit rechecks the original grant.
                submit(batch)


def read_segment(gateway,channel,deadline,permit,submit,*,quality=None,connection=None):
    from .fire_connection_guard import heartbeat
    if connection is not None and quality is not None:
        raise ValueError('Extended camera read requires standard quality')
    _,decoder,_ = runtime()
    permit()
    deadline = min(deadline,permit.deadline)
    if time.monotonic() >= deadline:
        raise TimeoutError('No read time remaining')
    with heartbeat(connection, deadline) as (pipe, pulse):
        _decode(decoder, gateway, channel, deadline, permit, submit, quality, pipe, pulse)


def _decode(decoder, gateway, channel, deadline, permit, submit, quality, pipe, pulse):
    from .config import settings
    from .media import stream_url
    from .instance_live_video import _stop
    inspector = quality.inspector if quality else None
    fd = inspector.child.fileno() if inspector else None
    inherited = pipe.fileno() if pipe else fd
    control = dict(connection_fd=inherited, stop_before=pulse.until) if pulse else {}
    opened_tick = time.monotonic()
    proc = subprocess.Popen([str(decoder),'-u',str(Path(__file__).with_name('instance_live_video_runner.py'))],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,close_fds=True,
        env={'PATH':os.defpath,'LANG':'C.UTF-8'}, **({'pass_fds':(inherited,)} if inherited is not None else {}))
    if pipe:
        pipe.close()
    if inspector:
        inspector.child.close()
    # This independent timer also closes the network if a database check stalls.
    def close():
        if proc.poll() is None:
            proc.kill()
    stopped=threading.Event()
    timer = (threading.Thread(target=pulse.watch, args=(stopped, close)) if pulse else
             threading.Timer(max(0.,deadline-time.monotonic()),close))
    timer.daemon=True
    def guard():
        # Database round trips must not stall the JPEG pipe or shift the
        # capture clock. A stalled authority check gets no indefinite grace.
        while not stopped.wait(.5):
            if time.monotonic() >= deadline:
                return
            try:
                permit()
                if pulse and proc.poll() is None and not stopped.is_set():
                    if time.monotonic() >= pulse.until:
                        close()
                        return
                    pulse.refresh()
            except Exception:
                close()
                raise
    try:
        timer.start()
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix='watch-grant') as checks:
            guard_task=checks.submit(guard)
            try:
                adjacent = settings().video_watch_adjacent
                extended = adjacent and settings().video_watch_interval_review
                proc.stdin.write(json.dumps(dict(url=stream_url(gateway,channel),adjacent=adjacent,
                                              interval_review=extended,
                                              parent_pid=os.getpid(),watch=True,deadline=deadline,
                                              segmented=True,media_clock=True,decode_clock=True,**control,
                                              **(dict(picture_mode=quality.mode, picture_fd=fd) if quality else {}))).encode()+b'\n')
                if quality and quality.mode == 'adaptive':
                    proc.stdin.flush()
                    quality.attach(proc.stdin)
                else:
                    proc.stdin.close()
                batches(proc,deadline,submit,clocked=True,adjacent=adjacent,timestamp=permit.stamp,
                        interval_review=extended,quality=quality,opened_tick=opened_tick,
                        **(dict(pulse=pulse) if pulse else {}))
            finally:
                stopped.set()
                guard_task.result()
    finally:
        stopped.set()
        if not pulse:
            timer.cancel()
        try:
            if quality:
                quality.fd = None
                proc.stdin.close()
        finally:
            _stop(proc)
