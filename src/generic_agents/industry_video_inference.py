"""Local only. Neither decoder nor inference process inherits service credentials."""
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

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
    return python, decoder, config


def infer(batch, context, pins):
    python, _, config = runtime()
    if pins != [config[k] for k in _PINS]:
        raise ValueError('model changed')
    request = dict(context=context, frames=[
        [stamp.isoformat(), base64.b64encode(image).decode('ascii')] for stamp, image in batch])
    raw = subprocess.run([str(python), '-I', str(Path(__file__).absolute())],
        input=json.dumps(request).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=20, check=True, env={**config, 'PATH': os.defpath, 'LANG': 'C.UTF-8',
                                     'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1'})
    rescored = json.loads(raw.stdout)
    if len(rescored) != len(batch):
        raise ValueError('incomplete predictions')
    return rescored


def capture(gateway, channel, validate, seconds):
    from .media import source_state, stream_url
    from .instance_live_video import _read_frame, _stop
    _, decoder, _ = runtime()
    first = source_state(gateway, channel)['source_id']
    validate()
    end = time.monotonic() + seconds
    frames = []
    proc = subprocess.Popen([str(decoder), '-u', str(Path(__file__).with_name('instance_live_video_runner.py'))],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
        env={'PATH': os.defpath, 'LANG': 'C.UTF-8'})
    try:
        proc.stdin.write(json.dumps(dict(url=stream_url(gateway, channel), parent_pid=os.getpid())).encode()+b'\n')
        proc.stdin.close()
        for _ in range(5):
            jpeg = _read_frame(proc, end)
            stamp = datetime.now().astimezone()
            validate()
            frames.append((stamp, jpeg))
    finally:
        _stop(proc)
    if source_state(gateway, channel)['source_id'] != first:
        raise ValueError('feed changed')
    return frames


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from generic_agents.smoke_detector import SmokeDetector
    packet = json.load(sys.stdin.buffer)
    detector = SmokeDetector.from_env()
    rows = [detector.analyze(base64.b64decode(raw, validate=True),
        captured_at=datetime.fromisoformat(stamp), **packet['context']) for stamp, raw in packet['frames']]
    print(json.dumps(rows, allow_nan=False))
