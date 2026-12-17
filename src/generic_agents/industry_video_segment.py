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


def batches(proc, deadline, submit, *, clocked=False):
    """Watch the authority even while the camera stalls. Never silently skip a batch."""
    from .instance_live_video import _read_exact, _read_frame
    from .fire_media_clock import Capture, HEADER
    pending, batch = [], Capture() if clocked else []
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
                seconds = min(expiry,deadline) - time.monotonic()
                if seconds <= 0:
                    if expiry < deadline:
                        raise TimeoutError('Silent camera')
                    break
                if not select.select([proc.stdout], [], [], min(seconds,.5))[0]:
                    continue
                try:
                    if clocked:
                        stamp=HEADER.unpack(_read_exact(proc,HEADER.size,min(expiry,deadline)))
                    raw = _read_frame(proc, min(expiry,deadline))
                except (TimeoutError, EOFError):
                    if time.monotonic() >= deadline:
                        break
                    raise
                received = datetime.now().astimezone()
                if time.monotonic() >= deadline:
                    break
                expiry = time.monotonic()+8
                batch.append((received,raw))
                if clocked:
                    batch.media.append(stamp)
                total += 1
                if len(batch)==5:
                    if len(pending)>=5:
                        raise TimeoutError('Processing queue full')
                    pending.append(scores.submit(ordered, pending[-1] if pending else None, batch))
                    batch = Capture() if clocked else []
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


def read_segment(gateway,channel,deadline,validate,submit):
    from .media import stream_url
    from .instance_live_video import _stop
    _,decoder,_ = runtime()
    validate()
    if time.monotonic() >= deadline:
        raise TimeoutError('No read time remaining')
    proc = subprocess.Popen([str(decoder),'-u',str(Path(__file__).with_name('instance_live_video_runner.py'))],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,close_fds=True,
        env={'PATH':os.defpath,'LANG':'C.UTF-8'})
    # This independent timer also closes the network if a database check stalls.
    def close():
        if proc.poll() is None:
            proc.kill()
    timer=threading.Timer(max(0.,deadline-time.monotonic()),close)
    timer.daemon=True
    stopped=threading.Event()
    def guard():
        # Database round trips must not stall the JPEG pipe or shift the
        # capture clock. A stalled authority check gets no indefinite grace.
        while not stopped.wait(.5):
            if time.monotonic() >= deadline:
                return
            try:
                validate()
            except Exception:
                close()
                raise
    try:
        timer.start()
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix='watch-grant') as checks:
            guard_task=checks.submit(guard)
            try:
                proc.stdin.write(json.dumps(dict(url=stream_url(gateway,channel),
                                              parent_pid=os.getpid(),watch=True,segmented=True,media_clock=True)).encode()+b'\n')
                proc.stdin.close()
                batches(proc,deadline,submit,clocked=True)
            finally:
                stopped.set()
                guard_task.result()
    finally:
        timer.cancel()
        _stop(proc)
