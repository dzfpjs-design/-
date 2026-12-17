"""Offline, pinned multi-proposal extraction. No labels or event time enter inference."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing as mp
from pathlib import Path
import time

from scripts import fire_bench as bench
from scripts.fire_localization import overlap
from generic_agents.smoke_fixed_view import _crops

FLOOR = .001
CAP = 24


def select_boxes(values, transform):
    """Apply class-agnostic NMS to normalized smoke boxes, preserving separate plumes."""
    import numpy as np
    if (values.ndim != 3 or values.shape[:2] != (1, 5) or not values.shape[2]
            or not np.isfinite(values).all() or values[0, 4].min() < 0 or values[0, 4].max() > 1):
        raise ValueError('Invalid detector output')
    top, left, rh, rw, x, y, w, h, width, height = transform
    preds = values[0].T
    valid = np.flatnonzero(preds[:, 4] >= FLOOR)
    hits = []
    for i in valid[np.argsort(-preds[valid, 4], kind='stable')]:
        cx, cy, bw, bh, score = map(float, preds[i])
        l, r = max(0., (cx-bw/2-left)/rw), min(1., (cx+bw/2-left)/rw)
        t, b = max(0., (cy-bh/2-top)/rh), min(1., (cy+bh/2-top)/rh)
        if l >= r or t >= b:
            continue
        box = [(x+w*l)/width, (y+h*t)/height, (x+w*r)/width, (y+h*b)/height]
        if not any(overlap(box, prior) >= .45 for _, prior in hits):
            hits.append((score, box))
            if len(hits) == CAP:
                break
    return hits


def _init(runtime):
    import cv2
    import onnxruntime as ort
    global sessions
    cv2.setNumThreads(1)
    sessions = []
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = cfg.inter_op_num_threads = 1
    cfg.add_session_config_entry('session.intra_op.allow_spinning', '0')
    for key, digest, size in [('PRIMARY', bench.PRIMARY, 1280), ('SECONDARY', bench.SECONDARY, 1024)]:
        source = Path(runtime['GA_SMOKE_'+key+'_ONNX'])
        if not 0 < source.stat().st_size < 256*1024**2:
            raise ValueError('Bad model size')
        raw = source.read_bytes()
        if bench.checksum(raw) != digest:
            raise ValueError('Wrong model')
        session = ort.InferenceSession(raw, cfg, providers=['CPUExecutionProvider'])
        sessions.append((session, session.get_inputs()[0].name, size))


def _detect(model, image, area):
    import cv2
    import numpy as np
    session, name, size = sessions[model]
    height, width = image.shape[:2]
    x, y, w, h = area
    scale = size / max(w, h)
    rw, rh = round(w*scale), round(h*scale)
    top, left = (size-rh)//2, (size-rw)//2
    canvas = np.full((size, size, 3), 114, np.uint8)
    canvas[top:top+rh, left:left+rw] = cv2.resize(image[y:y+h, x:x+w], (rw, rh))
    tensor = np.ascontiguousarray(canvas[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= 255
    return select_boxes(session.run(None, {name:tensor})[0],
        (top, left, rh, rw, x, y, w, h, width, height))


def _one(args):
    root, target, sample = args
    destination = target/(sample['sha256']+'.json')
    if destination.exists():
        read(destination)
        bench._read(root, sample)
        return
    start = time.perf_counter()
    image = bench._decode(bench._read(root, sample))
    h, w = image.shape[:2]
    full = (0, 0, w, h)
    fields = [_detect(0, image, full), _detect(1, image, full)]
    elapsed = time.perf_counter() - start
    fields += [_detect(0, image, crop) for crop in _crops(w, h)]
    result = dict(sha=sample['sha256'], size=[w, h], detections=fields,
                  full_ms=elapsed*1000, cost_ms=(time.perf_counter()-start)*1000)
    bench.save(destination, dict(result=result, digest=bench.checksum(bench.encode(result))))


def read(path):
    envelope = json.loads(path.read_bytes())
    row = envelope['result']
    if row['sha'] != path.stem or envelope['digest'] != bench.checksum(bench.encode(row)):
        raise ValueError('Cache integrity mismatch')
    return row


def run(source, target, runtime, workers):
    manifest = source.read_bytes()
    samples = json.loads(manifest)
    if not samples or len({s['sha256'] for s in samples}) != len(samples):
        raise ValueError('Expected distinct frames')
    target.mkdir(parents=True, exist_ok=True)
    protocol = dict(sources=bench._pin()['sources'],
        extraction=bench.checksum(Path(__file__).read_bytes()), weights=[bench.PRIMARY,bench.SECONDARY],
        manifest=bench.checksum(manifest), samples=len(samples))
    pin = target/'extraction.json'
    if pin.exists() and json.loads(pin.read_bytes()) != protocol:
        raise ValueError('Use a fresh directory for different inputs')
    bench.save(pin,protocol)
    with ProcessPoolExecutor(workers, mp_context=mp.get_context('spawn'), initializer=_init,
                             initargs=(json.loads(runtime.read_bytes()),)) as pool:
        jobs = ((source.resolve().parent,target,s) for s in samples)
        for i, _ in enumerate(pool.map(_one,jobs), 1):
            bench.save(target/'status.json', dict(done=i, total=len(samples), complete=i==len(samples)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source',type=Path)
    parser.add_argument('target',type=Path)
    parser.add_argument('runtime',type=Path)
    parser.add_argument('--workers',type=int,choices=range(1,5),default=3)
    a = parser.parse_args()
    run(a.source,a.target,a.runtime,a.workers)
