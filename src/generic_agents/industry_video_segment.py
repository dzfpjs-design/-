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


def batches(proc, deadline, submit):
    """Watch the authority even while the camera stalls. Never silently skip a batch."""
    from .instance_live_video import _read_frame
    pending, batch = [], []
    expiry = time.monotonic()+8
    total = 0
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='watch-score') as scores:
        try:
            while time.monotonic() < deadline:
                while pending and pending[0].done():
                    pending.pop(0).result()
                seconds = min(expiry,deadline) - time.monotonic()
                if seconds <= 0:
                    if expiry < deadline:
                        raise TimeoutError('Silent camera')
                    break
                if not select.select([proc.stdout], [], [], min(seconds,.5))[0]:
                    continue
                try:
                    raw = _read_frame(proc, min(expiry,deadline))
                except (TimeoutError, EOFError):
                    if time.monotonic() >= deadline:
                        break
                    if batch:
                        pending.append(scores.submit(submit,batch))
                    raise
                received = datetime.now().astimezone()
                if time.monotonic() >= deadline:
                    break
                expiry = time.monotonic()+8
                batch.append((received,raw))
                total += 1
                if len(batch)==5:
                    if len(pending)>=5:
                        raise TimeoutError('Processing queue full')
                    pending.append(scores.submit(submit, batch))
                    batch = []
            if not total:
                raise EOFError('No camera frames')
            if batch:
                pending.append(scores.submit(submit,batch))
        finally:
            # Stop taking new frames before waiting for the last inference.
            # On a broken feed, already read frames still need a chance to
            # report an alarm. Each submission rechecks authority before write.
            if proc.poll() is None:
                proc.kill()
            for future in pending:
                future.result()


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
                                              parent_pid=os.getpid(),watch=True,segmented=True)).encode()+b'\n')
                proc.stdin.close()
                batches(proc,deadline,submit)
            finally:
                stopped.set()
                guard_task.result()
    finally:
        timer.cancel()
        _stop(proc)
