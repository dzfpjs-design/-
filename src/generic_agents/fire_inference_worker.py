"""A private, bounded pipe to a reusable inference process. One workspace at a time."""
from __future__ import annotations

import atexit
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import select
import selectors
import subprocess
import sys
import threading
import time
from uuid import uuid4

_MAX_REQUEST = 8 * 1024**2
_MAX_REPLY = 65536
_MAX_CHILDREN = 4
_IDLE = 90
_TIMEOUT = 20.
_lock = threading.Lock()
_pool = []
_cooldowns = {}
_RETRY_AFTER = 120.


def recovery_provider(config):
    # Keep serial CPU as the default on machines without measured spare capacity.
    provider = config.get('GA_SMOKE_RECOVERY_PROVIDER','cpu')
    if provider not in ('cpu','cpu_parallel'):
        raise ValueError('Invalid smoke recovery processor')
    return provider


def _identity(workspace, python, config):
    # Changing either file (even at the same path) requires a fresh hash check.
    paths = [python, config['GA_SMOKE_PRIMARY_ONNX'], config['GA_SMOKE_SECONDARY_ONNX']]
    stats = [os.stat(path) for path in paths]
    return (workspace, tuple(sorted(config.items())), str(python),
            tuple((s.st_dev,s.st_ino,s.st_mtime_ns,s.st_ctime_ns,s.st_size) for s in stats))


def _transfer(pipe, deadline, data, *, writing=False):
    fd = pipe.fileno()
    view = memoryview(data)
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_WRITE if writing else selectors.EVENT_READ)
        while view:
            timeout = deadline - time.monotonic()
            if timeout <= 0 or not selector.select(timeout):
                raise TimeoutError('Smoke worker deadline')
            try:
                if writing:
                    n = os.write(fd,view)
                else:
                    block = os.read(fd,len(view))
                    n = len(block)
                    view[:n] = block
            except BlockingIOError:
                continue
            if not n:
                raise EOFError('Smoke worker closed')
            view = view[n:]


class _Child:
    def __init__(self, key, python, config):
        self.key = key
        self.busy = False
        self.used = time.monotonic()
        self.process = subprocess.Popen(
            [str(python),'-I','-u',str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**config,'PATH':os.defpath,'LANG':'C.UTF-8','OMP_NUM_THREADS':'1',
                 'OPENBLAS_NUM_THREADS':'1'}, close_fds=True, bufsize=0)
        try:
            for pipe in (self.process.stdin,self.process.stdout):
                os.set_blocking(pipe.fileno(), False)
        except BaseException:
            self.close()
            raise

    def close(self):
        proc = self.process
        if proc.poll() is None:
            proc.kill()
        proc.stdin.close()
        proc.stdout.close()
        proc.wait(timeout=2)

    def request(self, packet):
        deadline = time.monotonic()+_TIMEOUT
        raw = json.dumps(packet,allow_nan=False,separators=(',',':')).encode()
        if not 0 < len(raw) <= _MAX_REQUEST:
            raise ValueError('Invalid batch size')
        _transfer(self.process.stdin,deadline,len(raw).to_bytes(4,'big')+raw,writing=True)
        size = bytearray(4)
        _transfer(self.process.stdout,deadline,size)
        length = int.from_bytes(size,'big')
        limit = _MAX_REPLY + (520 * 1024 if packet.get('context',{}).get('_segment') else 0)
        if not 0 < length <= limit:
            raise ValueError('Invalid smoke response length')
        buf = bytearray(length)
        _transfer(self.process.stdout,deadline,buf)
        reply = json.loads(buf)
        rows = reply['rows']
        if (reply['id'] != packet['id'] or not isinstance(rows,list)
                or len(rows)!=len(packet['frames']) or not all(isinstance(row,dict) for row in rows)):
            raise ValueError('Mismatched smoke response')
        return rows


def _checkout(key, python, config):
    with _lock:
        for worker in list(_pool):
            if not worker.busy and (worker.process.poll() is not None or
                    time.monotonic()-worker.used > _IDLE-5):
                _pool.remove(worker)
                worker.close()
        worker = next((w for w in _pool if w.key==key and not w.busy), None)
        if not worker:
            if len(_pool)>=_MAX_CHILDREN:
                oldest=min((w for w in _pool if not w.busy),key=lambda w:w.used,default=None)
                if oldest is None:
                    raise RuntimeError('No local detector available')
                _pool.remove(oldest)
                oldest.close()
            worker=_Child(key, python, config)
            _pool.append(worker)
        worker.busy=True
        return worker


def close_workers():
    with _lock:
        children = list(_pool)
        _pool.clear()
        _cooldowns.clear()
    for child in children:
        child.close()


def analyze(python, config, batch, context, validate=None):
    if not 1<=len(batch)<=5 or any(not 0<len(frame)<=1024**2 for _,frame in batch):
        raise ValueError('Invalid capture batch')
    key = _identity(context['scope_id'],python,config)
    packet = dict(id=uuid4().hex,context=context,frames=[
        [stamp.isoformat(),base64.b64encode(raw).decode('ascii')] for stamp,raw in batch])
    if config.get('GA_SMOKE_PROVIDER') != 'coreml':
        return _execute(key, python, config, packet)
    started = time.monotonic()
    with _lock:
        for expired in [k for k, until in _cooldowns.items() if until <= started]:
            del _cooldowns[expired]
        skip = key in _cooldowns
    if not skip:
        try:
            rows = _execute(key, python, config, packet)
        except (EOFError, OSError):
            # Native termination and timeouts never return a partial answer.
            # A slow attempt consumes this cycle. The next one uses CPU.
            _cool_down(key)
            if validate is None or time.monotonic() - started >= _TIMEOUT / 2:
                raise
            validate()
        else:
            if any(row.get('compute_recovered') for row in rows):
                _cool_down(key)
            return rows
    cpu = {**config, 'GA_SMOKE_PROVIDER': recovery_provider(config)}
    cpu_key = _identity(context['scope_id'], python, cpu)
    if cpu_key[3] != key[3]:
        raise ValueError('Smoke runtime changed')
    rows = _execute(cpu_key, python, cpu, packet)
    for row in rows:
        row['compute_recovered'] = True
    return rows


def _cool_down(key):
    with _lock:
        _cooldowns[key] = time.monotonic() + _RETRY_AFTER


def prepare_readers(workspace, python, config):
    """Only on dedicated node startup, before any camera is reserved."""
    key = _identity(workspace, python, config)
    try:
        _prepare(key, python, config)
    except (EOFError, OSError):
        # Same fallback and recovery marker as a failure on a real batch.
        if config['GA_SMOKE_PROVIDER'] != 'coreml':
            raise
        cpu = {**config, 'GA_SMOKE_PROVIDER': recovery_provider(config)}
        fallback = _identity(workspace, python, cpu)
        if key[3] != fallback[3]:
            raise ValueError('Smoke runtime changed')
        _prepare(fallback, python, cpu)
        _cool_down(key)


def _prepare(key, python, config):
    from concurrent.futures import ThreadPoolExecutor
    children = []
    ready = False
    try:
        # Check out every slot before issuing requests. A fast process must
        # not answer on behalf of another process that has yet to load.
        for _ in range(_MAX_CHILDREN):
            children.append(_checkout(key, python, config))
        with ThreadPoolExecutor(max_workers=_MAX_CHILDREN) as pool:
            pending = [pool.submit(child.request, dict(id=uuid4().hex, prepare=True, frames=[]))
                       for child in children]
            for result in pending:
                if result.result() != []:
                    raise ValueError('Unexpected model preparation response')
        if key != _identity(key[0], python, config):
            raise ValueError('Smoke runtime changed')
        ready = True
    finally:
        for child in children:
            _release(child, ready)


def _release(child, keep):
    with _lock:
        if child in _pool:
            if keep:
                child.busy=False
                child.used=time.monotonic()
            else:
                _pool.remove(child)
                child.close()


def _execute(key, python, config, packet):
    child = _checkout(key,python,config)
    keep = False
    try:
        result = child.request(packet)
        if key != _identity(packet['context']['scope_id'],python,config):
            raise ValueError('Smoke runtime changed')
        keep = not any(r.get('compute_recovered') for r in result)
        return result
    finally:
        _release(child, keep)


def _score(detector, frames, context):
    # Reusable children never own history. A single authorized read can
    # carry its own bounded descriptor window across adjacent requests.
    context=dict(context)
    window=context.pop('_segment',None)
    paired=context.pop('_check_pairs',False)
    detector._history.clear()
    try:
        if getattr(detector, '_parallel_cpu', False) is True and 2 <= len(frames) <= 5:
            rows = detector._ordered_batch(frames, **context)
        else:
            rows = [detector.analyze(raw,captured_at=stamp,**context) for stamp,raw in frames]
        if paired:
            from generic_agents.smoke_fixed_view import same_background
            key = tuple(context[k] for k in ('scope_id', 'source_id', 'view_id', 'threshold'))
            views = list(detector._history.get(key, ()))
            if len(views) == len(rows) and len(rows)%2 == 0:
                for i in range(0,len(views),2):
                    a,b = views[i:i+2]
                    rows[i]['pair_aligned'] = (a.pixels_sha256 != b.pixels_sha256
                                                and same_background(a,b))
        if window and rows:
            try:
                from generic_agents.fire_visibility import inspect_frames
                from generic_agents.fire_temporal import handoff
                inspect_frames(rows,frames)
                rows[-1]['_next_window']=handoff(detector,frames,context,rows,window,paired=paired)
            except Exception:
                # A broken optional comparison must not discard a primary alarm.
                for row in rows:
                    row.pop('view_stable', None)
                    row.pop('temporal_review', None)
                    row['comparison_failed'] = True
        return rows
    finally:
        detector._history.clear()


def _infer(detector, packet, provider):
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_visibility import inspect_frames
    frames=[(datetime.fromisoformat(stamp),base64.b64decode(raw,validate=True))
            for stamp,raw in packet['frames']]
    context=packet['context']
    try:
        if detector is None:
            detector=load_detector(provider)
        rows=_score(detector,frames,context)
        if provider=='coreml':
            if any(r['secondary_score'] is None for r in rows):
                raise ValueError('Missing accelerated output')
            # Tiny numerical differences must not flip a primary decision
            # at the configured boundary. Recompute the original batch.
            if any(abs(r['smoke_probability']-context['threshold'])<=.0001
                   or r.get('_check_regions') for r in rows):
                rows=_score(load_detector('cpu'),frames,context)
    except Exception:
        if provider!='coreml':
            raise
        rows=_score(load_detector(recovery_provider(os.environ)),frames,context)
        for row in rows:
            row['compute_recovered']=True
        detector=None
    for row in rows:
        row.pop('_check_regions', None)
    return detector,rows if all('visibility' in row for row in rows) else inspect_frames(rows,frames)


def _serve():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    detector=None
    provider=os.environ.get('GA_SMOKE_PROVIDER','cpu')
    while select.select([sys.stdin.buffer],[],[],_IDLE)[0]:
        header=sys.stdin.buffer.read(4)
        if not header:
            return
        length=int.from_bytes(header,'big')
        if len(header)!=4 or not 0<length<=_MAX_REQUEST:
            raise ValueError('Invalid request length')
        packet=json.loads(sys.stdin.buffer.read(length))
        if packet.get('prepare') is True and packet.get('frames') == []:
            # Exercise both sessions without a camera identity, time, score
            # history, observation, or a call into the alarm pipeline.
            from generic_agents.fire_compute import load_detector
            import numpy as np
            if detector is None:
                detector = load_detector(provider)
            for model in (detector.primary, detector.secondary):
                model(np.zeros((model.size, model.size, 3), dtype=np.uint8))
            rows = []
        else:
            detector,rows=_infer(detector,packet,provider)
        raw=json.dumps(dict(id=packet['id'],rows=rows),allow_nan=False).encode()
        del packet, rows
        sys.stdout.buffer.write(len(raw).to_bytes(4,'big')+raw)
        sys.stdout.buffer.flush()
        if detector is None:
            return


if __name__=='__main__':
    _serve()
else:
    atexit.register(close_workers)
