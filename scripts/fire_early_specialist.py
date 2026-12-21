"""Closed development replay. A worker sees only ordered photo references, no labels."""
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort

from scripts import fire_canopy as canopy, fire_shift_packets as packets
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

REPLAY = 'a4b9fff5e3c0fc8f96d3bb45ef78aecac74b3fced56befe9d6e60d604c25ad05'
SPATIAL = '99c7ba5f029883571f2f400ecd7d46236309312ce51815e1718f71975934ae10'
METHODS = ('yolo11n', 'yolov8s', 'smokeynet', 'temporal', 'terrain', 'raccoon', 'full', 'assisted')
OFFLINE = dict(training=False, field_evidence=False, acceptance=False)
RULES = dict(model='raccoon', minimum=.5, top=1, primary_weak=.2,
             supplemental_weak=.5, preserved='temporal', methods=METHODS, iou=.5,
             first=60, warmup=3, collapse=120, prehistory='same human group')


def selection(table):
    rec, refs, _ = table
    if rec['role'] == 'no_smoke':
        return list(range(len(refs)))
    clock = rec['human']
    return [i for i, f in enumerate(rec['frames'])
            if clock['group_first'] <= f['epoch'] <= min(clock['R']+60, clock['group_last'])]


def prepare(raw, replay, dest):
    packets.private(dest)
    tables = packets.corpus(raw)
    kept = verified_json(replay/'replay-plan.json', REPLAY)['retained']
    check(len(set(kept)) == len(kept) == 119, 'Changed sampling')
    tables = {k:tables[k] for k in kept}
    selected = {k:selection(t) for k,t in tables.items()}
    manifest = dict(previous=REPLAY, labels=SPATIAL, weights=canopy.MODELS['raccoon'],
                    rules=RULES, selected=selected, cv=cv2.__version__, ort=ort.__version__,
                    numpy=np.__version__, code={p.name:digest(p.read_bytes()) for p in
                      (Path(__file__), Path(canopy.__file__), Path(packets.__file__))}, **OFFLINE)
    publish(dest/'expert-plan.json', manifest)
    return digest((dest/'expert-plan.json').read_bytes()), tables, selected


def init(weights):
    global model
    cv2.setNumThreads(1)
    model = canopy.load(weights, 'raccoon')


def worker(task):
    raw, dest, key, refs, pin = task
    path = dest/(key+'.json')
    marker = path.with_suffix('.sha256')
    if not marker.exists():
        output = []
        for ref in refs:
            image = packets.decode(raw, ref)
            start = perf_counter()
            boxes = canopy.detect(model, image)
            duration = round((perf_counter()-start)*1000, 3)
            output.append(dict(key=ref['sha256'], boxes=boxes, ms=duration))
        publish(path, dict(plan=pin, clip=key, rows=output, **OFFLINE))
        publish(marker, digest(path.read_bytes()))
    expected = json.loads(marker.read_bytes())
    validate(verified_json(path, expected), key, pin, refs)
    return key, expected


def validate(result, key, pin, refs):
    check(result['plan'] == pin and result['clip'] == key and
          len(result['rows']) == len(refs), 'Unexpected prediction count')
    canopy.check(result['rows'], [dict(digest=r['sha256']) for r in refs])
    return result['rows']


def run(raw, replay, dest, weights, workers):
    pin, tables, selected = prepare(raw, replay, dest)
    check(1 <= workers <= 6, 'Unexpected worker count')
    tasks = [(raw, dest, k, [tables[k][1][i] for i in indices], pin) for k,indices in selected.items()]
    print('plan', pin, 'photos', sum(map(len, selected.values())), flush=True)
    index = {}
    with ProcessPoolExecutor(max_workers=workers, initializer=init, initargs=(weights,)) as pool:
        for key, expected in pool.map(worker, tasks):
            index[key] = expected
            if len(index) % 10 == 0:
                print('verified', len(index), flush=True)
    publish(dest/'expert-index.json', dict(plan=pin, views=index, **OFFLINE))
    print('index', digest((dest/'expert-index.json').read_bytes()))


if __name__ == '__main__':
    run(*map(Path,sys.argv[1:5]), int(sys.argv[5]))
