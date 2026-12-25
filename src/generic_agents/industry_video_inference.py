"""Local only. Neither decoder nor inference process inherits service credentials."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time

from .fire_adjacent import ReviewBusy
from .fire_inference_worker import _MAX_CHILDREN, recovery_provider

# The decoder may be waiting on network or permission checks. Reserve scarce
# inference workers only for the batch being processed, never for a whole read.
_lanes = threading.BoundedSemaphore(_MAX_CHILDREN)
_QUEUE_TIMEOUT = 5.
_order = threading.Lock()
_waiting = []

_PINS = ('GA_SMOKE_PRIMARY_SHA256', 'GA_SMOKE_SECONDARY_SHA256')
_MODELS = ('GA_SMOKE_PRIMARY_ONNX', 'GA_SMOKE_SECONDARY_ONNX')


def runtime():
    from .config import settings
    # An immutable service launcher may deliberately strip inherited variables.
    # Only the account owner can configure executable paths, never a workspace.
    env = os.environ
    if not any(k in env for k in _PINS + _MODELS + ('GA_SMOKE_PYTHON',)):
        file = Path.home()/'.config'/'generic-agents'/'smoke-runtime.json'
        if file.exists():
            for path in (file.parent.parent, file.parent, file):
                info = path.lstat()
                if info.st_uid != os.getuid() or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                    raise ValueError('unsafe smoke configuration')
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16384 or info.st_mode & 0o077:
                raise ValueError('invalid smoke configuration')
            env = json.loads(file.read_text())
            if (not isinstance(env, dict) or not all(isinstance(x, str) for x in env.values())
                    or env.get('storage') != str(settings().storage_dir.resolve())):
                raise ValueError('incorrect smoke configuration scope')
    python = Path(env.get('GA_SMOKE_PYTHON', ''))
    decoder = (settings().specialist_python.absolute() if env is os.environ
               else Path(env.get('GA_SPECIALIST_PYTHON', '')))
    config = {k: env.get(k, '') for k in _PINS + _MODELS}
    if (not all(Path(k).is_absolute() and Path(k).is_file() for k in
                [python, decoder, *(config[n] for n in _MODELS)])
            or not all(os.access(p, os.X_OK) for p in (python,decoder))
            or not all(re.fullmatch('[0-9a-f]{64}', config[n]) for n in _PINS)
            or config[_PINS[0]] == config[_PINS[1]]):
        raise ValueError('missing detector')
    config['GA_SMOKE_PROVIDER']=env.get('GA_SMOKE_PROVIDER','cpu')
    if config['GA_SMOKE_PROVIDER'] not in ('cpu','coreml','cpu_parallel'):
        raise ValueError('invalid smoke processor')
    if 'GA_SMOKE_RECOVERY_PROVIDER' in env:
        config['GA_SMOKE_RECOVERY_PROVIDER'] = recovery_provider(env)
    return python, decoder, config


def _handoff():
    # Called with _order held. Reserve at most one slot per waiter. A slow
    # permission check must not tie up the other inference processes.
    if _waiting:
        _waiting.pop(0).set()
    else:
        _lanes.release()


def _acquire_lane(validate):
    # Semaphore wake-ups are not FIFO. A busy camera must not take another
    # turn while a peer is rechecking its permit. Never hold _order over SQL.
    with _order:
        if not _waiting and _lanes.acquire(blocking=False):
            return False
        turn = threading.Event()
        _waiting.append(turn)
    try:
        end = time.monotonic() + _QUEUE_TIMEOUT
        while (remaining := end-time.monotonic()) > 0:
            if turn.wait(min(.5, remaining)):
                return True
            if validate:
                validate()
        raise TimeoutError('Smoke inference queue full')
    except BaseException:
        with _order:
            if turn.is_set():
                _handoff()
            else:
                _waiting.remove(turn)
        raise


def _try_idle():
    if not _order.acquire(blocking=False):
        return False
    try:
        return not _waiting and _lanes.acquire(blocking=False)
    finally:
        _order.release()


def infer(batch, context, pins, validate=None):
    if isinstance(context, dict) and context.get('_check_pairs') is True:
        # The adjacent and interval checks both run on the scoring thread.
        # Never join the primary FIFO or spend its timeout on optional work.
        if not _try_idle():
            raise ReviewBusy
        waited = False
    else:
        waited = _acquire_lane(validate)
    try:
        if waited and validate:
            validate()
        return _infer(batch,context,pins,validate)
    finally:
        with _order:
            _handoff()


def inspect_detail(stamp, data, context, pins, validate):
    """Use only an available inference slot. No waiting or main sequence history."""
    if not _try_idle():
        raise TimeoutError("No optional inference slot")
    try:
        independent = {k: context[k] for k in ('scope_id', 'source_id', 'view_id', 'threshold')}
        result, = _infer([(stamp, data)], independent, pins, validate)
        return dict(primary=result['smoke_probability'], box=result.get('box'))
    finally:
        with _order:
            _handoff()


def _infer(batch, context, pins, validate):
    python, _, config = runtime()
    if pins != [config[k] for k in _PINS]:
        raise ValueError('model changed')
    from .fire_inference_worker import analyze
    rows = analyze(python, config, batch, context, validate)
    window = context.get('_segment')
    if window and rows:
        following = rows[-1].pop('_next_window',{})
        if not context.get('_check_pairs'):
            if 'area' in window and isinstance(following.get('area'),dict):
                window['area'] = following.pop('area')
                window['area_checked'] = True
            window['history'] = following
    return rows


class InterruptedPoll(list):
    """Only frames verified before a transport interruption, never a decoder error."""

    def __init__(self,frames,reason):
        super().__init__(frames)
        self.interruption = reason


def capture(gateway, channel, permit, seconds):
    from .media import source_state, stream_url
    from .instance_live_video import _read_frame, _stop
    _, decoder, _ = runtime()
    end = min(permit.deadline,time.monotonic() + seconds)
    first = source_state(gateway, channel)['source_id']
    permit()
    if time.monotonic() >= end:
        raise TimeoutError('camera read expired')
    frames = []
    proc = subprocess.Popen([str(decoder), '-u', str(Path(__file__).with_name('instance_live_video_runner.py'))],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
        env={'PATH': os.defpath, 'LANG': 'C.UTF-8'})
    try:
        proc.stdin.write(json.dumps(dict(url=stream_url(gateway, channel), parent_pid=os.getpid(),
                                        watch=True, deadline=end)).encode()+b'\n')
        proc.stdin.close()
        for _ in range(5):
            # Never catch rejection by the permission check or the JPEG parser.
            try:
                jpeg = _read_frame(proc, end)
            except (TimeoutError, EOFError) as exc:
                if not frames:
                    raise
                frames = InterruptedPoll(frames,type(exc).__name__)
                break
            stamp = permit.stamp()
            if time.monotonic() >= end:
                if not frames:
                    raise TimeoutError('camera read expired')
                frames = InterruptedPoll(frames,'TimeoutError')
                break
            permit()
            frames.append((stamp, jpeg))
    finally:
        _stop(proc)
    if source_state(gateway, channel)['source_id'] != first:
        raise ValueError('feed changed')
    if isinstance(frames,InterruptedPoll):
        permit()
    return frames
