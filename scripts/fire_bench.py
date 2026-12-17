"""Private, offline event replay. Never opens camera feeds, URLs or the business database."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import math
import multiprocessing
import os
from pathlib import Path
import time

from generic_agents.smoke_detector import SmokeDetector, _decode, _Detector


# Predeclared settings, including the exact s-model release with a single
# "item" output documented as smoke. Do not accept arbitrary renamed models.
PRIMARY = 'a57792ebf357366d93c1ab01f9e9054c306ed2fad6cddf8df5fc2bd2df9005bf'
SECONDARY = 'a79cedbe557230f2e16af2a3506cd524dcb6afd2a8fdd9c1c5b9173b5d8c94e6'
CANDIDATE = '5c17b5f917b3cd61bafd15b808cbe3c3b03e054e2e9f09ca72f6309d53d8e76b'
THRESHOLD = .5
MODELS = ('yolo11n', 'yolov8s', 'yolo11s', 'primary_or_review')
EXCLUDED = ('20160604', '20160619', '20160711', '20160718', '20261015')


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode()


def checksum(data):
    return sha256(data).hexdigest()


def save(target, value):
    tmp = target.with_suffix('.tmp')
    with tmp.open('wb') as stream:
        stream.write(encode(value))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, target)


def _pin():
    import generic_agents.smoke_detector as smoke
    root = Path(smoke.__file__).parent
    files = [Path(__file__)] + [root / name for name in (
        'smoke_detector.py', 'smoke_sequence.py', 'smoke_fixed_view.py', 'smoke_triage.py')]
    return {'weights': [PRIMARY, SECONDARY, CANDIDATE], 'threshold': THRESHOLD,
            'excluded': list(EXCLUDED), 'sources': {f.name: checksum(f.read_bytes()) for f in files}}


class Candidate:
    """Pyronear's Tenacious Tiger. Same pre-NMS layout, pinned class metadata."""
    def __init__(self, path):
        import onnxruntime as ort
        if path.stat().st_size > 80 * 1024**2:
            raise ValueError('Oversized weight')
        data = path.read_bytes()
        if checksum(data) != CANDIDATE:
            raise ValueError('Candidate digest mismatch')
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        self.model = ort.InferenceSession(data, sess_options=options, providers=['CPUExecutionProvider'])
        inputs, outputs = self.model.get_inputs(), self.model.get_outputs()
        if (self.model.get_modelmeta().custom_metadata_map.get('names') != "{0: 'item'}"
                or len(inputs) != 1 or len(outputs) != 1 or inputs[0].type != 'tensor(float)'
                or inputs[0].shape[1] != 3 or outputs[0].shape[1] != 5):
            raise ValueError('Candidate signature mismatch')
        self.name = inputs[0].name
        self.size = 1024

    __call__ = _Detector.__call__


def check_manifest(manifest):
    if not isinstance(manifest, list):
        raise ValueError('An array of observations is required')
    events, splits, sequences = defaultdict(list), {}, {}
    checksums, stamps = set(), set()
    for sample in manifest:
        fid, split = sample['fire_id'], sample['split']
        if not fid or split not in {'blind', 'development'}:
            raise ValueError('Unspecified event or split')
        if splits.setdefault(fid, split) != split:
            raise ValueError('Split leakage')
        stream = (sample['group'], sample['site'], sample['view'])
        if sequences.setdefault(stream, fid) != fid:
            raise ValueError('Camera sequence reused for another event')
        if split == 'blind' and any(str(s).startswith(EXCLUDED) for s in (fid, *stream)):
            raise ValueError('Previously reviewed event in blind set')
        stamp, offset = sample['timestamp'], sample['t']
        if (not all(type(x) in (int, float) and math.isfinite(x) for x in (stamp, offset))
                or sample['truth'] not in (0, 1, None)):
            raise ValueError('Bad timestamp, offset or truth')
        if (stream, stamp) in stamps or sample['sha256'] in checksums:
            raise ValueError('Duplicate frame')
        stamps.add((stream, stamp))
        checksums.add(sample['sha256'])
        events[fid].append(sample)
    return {k: sorted(v, key=lambda r: (r['timestamp'], r['group'])) for k, v in events.items()}


def _read(root, sample):
    image = (root / sample['file']).resolve()
    if not image.is_relative_to(root) or not 0 < image.stat().st_size <= 20*1024**2:
        raise ValueError('Bad frame path')
    data = image.read_bytes()
    if checksum(data) != sample['sha256']:
        raise ValueError('Frame digest mismatch')
    return data


def _init(worker_config, candidate):
    import cv2
    global _detector, _candidate
    cv2.setNumThreads(1)
    _detector = SmokeDetector(worker_config['GA_SMOKE_PRIMARY_ONNX'],
                              worker_config['GA_SMOKE_SECONDARY_ONNX'],
                              primary_sha256=PRIMARY, secondary_sha256=SECONDARY)
    _candidate = Candidate(candidate)


def _run_one(root, samples):
    # The same persistent process can retry a previously interrupted sequence.
    # Reset history per replay so no prior job or later frame can affect it.
    _detector._history.clear()
    results = []
    for sample in samples:
        data = _read(root, sample)
        started = time.perf_counter()
        first = _detector.analyze(data, captured_at=datetime.fromtimestamp(
            sample['timestamp'], timezone.utc), scope_id=sample['fire_id'],
            source_id=sample['site'], view_id=sample['group']+'@'+sample['view'],
            threshold=THRESHOLD)
        if first['secondary_score'] is None:
            raise ValueError('Incomplete auxiliary output')
        elapsed = time.perf_counter() - started
        started = time.perf_counter()
        score, box = _candidate(_decode(data))
        results.append(dict(sha256=sample['sha256'], yolo11n=first['smoke_probability'],
            yolov8s=first['secondary_score'], yolo11s=score, box=first['box'],
            second_box=first['secondary_box'], candidate_box=box,
            primary_or_review=first['follow_up'], category=first['category'],
            review_box=first.get('follow_up_box'), issue=first.get('observation_issue'),
            dual_wall_ms=round(1000*elapsed, 2),
            third_wall_ms=round(1000*(time.perf_counter()-started), 2)))
    return results


def _store(root, samples, folder, signature):
    scores = _run_one(root, samples)
    obj = {'event': samples[0]['fire_id'], 'signature': signature, 'scores': scores}
    save(folder / (signature+'.json'), dict(obj, integrity=checksum(encode(obj))))
    return len(scores)


def _load(root, samples, folder, signature):
    target = folder / (signature+'.json')
    if not target.is_file():
        return None
    obj = json.loads(target.read_bytes())
    if (obj.pop('integrity') != checksum(encode(obj)) or obj['signature'] != signature
            or obj['event'] != samples[0]['fire_id']
            or [r['sha256'] for r in obj['scores']] != [r['sha256'] for r in samples]):
        raise ValueError('Checkpoint mismatch')
    for sample in samples:
        _read(root, sample)
    return obj['scores']


def run(manifest, config, candidate, output, *, jobs, watch, expected):
    root = manifest.resolve().parent
    output.mkdir(exist_ok=True, parents=True)
    folder = output/'events'
    folder.mkdir(exist_ok=True)
    pin = _pin()
    plan = root / 'plan.json'
    pin['plan'] = checksum(plan.read_bytes()) if plan.is_file() else None
    pin['jobs'] = jobs
    lock = output/'protocol.json'
    if lock.exists() and json.loads(lock.read_bytes()) != pin:
        raise ValueError('Changed model, code or plan requires a fresh output directory')
    save(lock, pin)
    settings = json.loads(config.read_text())
    pinned = {k: settings[k] for k in ('GA_SMOKE_PRIMARY_ONNX', 'GA_SMOKE_SECONDARY_ONNX')}
    known = {}
    scores = {}
    deadline = time.monotonic()+watch
    with ProcessPoolExecutor(jobs, mp_context=multiprocessing.get_context('spawn'),
                             initializer=_init, initargs=(pinned, candidate)) as pool:
        while True:
            raw = manifest.read_bytes()
            events = check_manifest(json.loads(raw))
            current = {k: checksum(encode([pin, v])) for k, v in events.items()}
            if any(current.get(k) != v for k, v in known.items()):
                raise ValueError('Changed or removed event while following an append-only manifest')
            pending = {}
            for k, rows in events.items():
                sig = current[k]
                if k not in known:
                    existing = _load(root, rows, folder, sig)
                    if existing is not None:
                        scores[k] = existing
                        known[k] = sig
                    else:
                        pending[k] = pool.submit(_store, root, rows, folder, sig)

            def progress(done=False):
                save(output/'status.json', dict(complete=len(known), total=len(events),
                     frames=sum(len(s) for s in scores.values()), finished=done,
                     updated=datetime.now(timezone.utc).isoformat()))

            progress()
            for k, task in pending.items():
                task.result()
                scores[k] = _load(root, events[k], folder, current[k])
                known[k] = current[k]
                progress()
            if (not watch or time.monotonic() >= deadline
                    or (expected and len(known) >= expected)):
                if manifest.read_bytes() != raw or _pin() != {
                        k: v for k, v in pin.items() if k not in ('plan', 'jobs')}:
                    raise ValueError('Snapshot changed before publishing, resume after stabilization')
                result = {'manifest_sha256': checksum(raw), 'protocol_sha256': checksum(encode(pin)),
                          'events': known, 'event_count': len(events), 'complete': bool(events) and
                          (not expected or len(events) == expected)}
                save(output/'results.json', result)
                progress(done=result['complete'])
                return result
            time.sleep(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('manifest','runtime','candidate','output'):
        parser.add_argument(field, type=Path)
    parser.add_argument('--jobs', default=1, type=int, choices=range(1, 9))
    parser.add_argument('--watch', type=int, default=0, help='Bounded wait in seconds for incoming events')
    parser.add_argument('--expected', type=int, default=0, help='Required event count, zero means use snapshot')
    args = parser.parse_args()
    os.umask(0o077)
    result = run(args.manifest, args.runtime, args.candidate, args.output,
                 jobs=args.jobs, watch=args.watch, expected=args.expected)
    print('Events',result['event_count'],'complete',result['complete'])
    if not result['complete']:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
