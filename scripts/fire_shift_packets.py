"""Reconstruct missing development-only boxes for a paired smoke replay."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import onnxruntime as ort

from generic_agents import smoke_detector
from generic_agents.smoke_sequence import _box, _WEAK_FLOOR
from scripts import fire_bench as bench, fire_cite_score as cite, fire_tube_boxes as photos
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json


def private(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    check(path.resolve() == path.absolute() and not path.stat().st_mode & 0o077,
          'Expected private output directory')


def corpus(raw):
    clock, images, _ = cite.validate_sources(raw)
    expected = verified_json(raw/'comparison.json', photos.LEGACY)['predictions']
    index = verified_json(raw/'replay/index.json', expected)
    check(index['run'] == cite.RUN and _WEAK_FLOOR == .2 and bench.THRESHOLD == .5, 'Changed inference')
    tables = {}
    for key, record in sorted(clock.items()):
        split = record['split']
        if split not in ('train', 'val'):
            continue
        refs = images[key]
        check(all(s.startswith('pyronear2025/data/'+split+'/') for s in refs['source']),
              'Split mismatch')
        frozen = cite.packet(raw/'replay', key, refs, cite.RUN, index['views'][key])
        times = [row['epoch'] for row in record['frames']]
        check(times == sorted(set(times)), 'Out-of-order exposure')
        for t, ref, item in zip(times, refs['frames'], frozen, strict=True):
            check(t == item['epoch'] + times[0] and ref['sha256'] == item['sha256'],
                  'Shifted exposure')
            cite.decisions(item, bench.THRESHOLD)
        tables[key] = (record, refs['frames'], frozen)
    check(len(tables) == 130 and sum(len(t[1]) for t in tables.values()) == 10342,
          'Incomplete development panel')
    return tables


def wanted(votes):
    """Only observations that can participate in a weak-frame review need boxes."""
    return [i for i, v in enumerate(votes) if v['yolo11n']['score'] >= _WEAK_FLOOR]


def freeze(tables, folder):
    private(folder)
    plan = dict(clock=cite.CLOCK, photos=cite.FRAMES, run=cite.RUN, predictions=photos.LEGACY,
                splits=['train', 'val'], training=False, field_evidence=False,
                primary=bench.PRIMARY, secondary=bench.SECONDARY, floor=_WEAK_FLOOR,
                opencv=cv2.__version__, numpy=np.__version__, runtime=ort.__version__,
                code={p.name: digest(p.read_bytes()) for p in
                      (Path(__file__), Path(smoke_detector.__file__), Path(cite.__file__))},
                views={k: wanted(v) for k, (_, _, v) in tables.items()})
    publish(folder/'boxes-plan.json', plan)
    return digest((folder/'boxes-plan.json').read_bytes())


def init():
    global detector
    cv2.setNumThreads(1)
    config = json.loads((Path.home()/'.config/generic-agents/smoke-runtime.json').read_bytes())
    detector = bench.SmokeDetector(config['GA_SMOKE_PRIMARY_ONNX'], config['GA_SMOKE_SECONDARY_ONNX'],
                                   primary_sha256=bench.PRIMARY, secondary_sha256=bench.SECONDARY)


def decode(raw, ref):
    data = photos.read(raw, dict(file=ref['file'], sha=ref['sha256']))
    return smoke_detector._decode(data)


def verify(packet, pin, key, votes):
    rows = packet['rows']
    check(packet['plan'] == pin and packet['key'] == key and
          [r['i'] for r in rows] == wanted(votes), 'Incomplete boxes')
    for row in rows:
        vote = votes[row['i']]
        check(row['sha'] == vote['sha256'] and
              row['score'] == vote['yolo11n']['score'] and
              row['secondary'] == vote['temporal']['secondary'], 'Different detection scores')
        check(all(row[k] is None or _box(row[k]) is not None for k in ('box', 'second_box')),
              'Invalid box')
        if vote['yolo11n']['response']:
            check(row['box'] == vote['yolo11n']['box'], 'Primary alarm box differs')
    return rows


def worker(task):
    raw, folder, pin, key, refs, votes = task
    path = folder/(key+'.json')
    marker = path.with_suffix('.sha256')
    if not marker.exists():
        rows = []
        for i in wanted(votes):
            image = decode(raw, refs[i])
            score, box = detector.primary(image)
            secondary, other = detector.secondary(image)
            rows.append(dict(i=i, sha=refs[i]['sha256'], score=score, secondary=secondary,
                             box=list(box) if box else None, second_box=list(other) if other else None))
        packet = dict(plan=pin, key=key, rows=rows)
        verify(packet, pin, key, votes)
        publish(path, packet)
        publish(marker, digest(path.read_bytes()))
    expected = json.loads(marker.read_bytes())
    verify(verified_json(path, expected), pin, key, votes)
    return key, expected


def run(raw, folder, workers):
    tables = corpus(raw)
    pin = freeze(tables, folder)
    check(1 <= workers <= 6, 'Worker count')
    tasks = [(raw, folder, pin, k, refs, votes) for k, (_, refs, votes) in tables.items()]
    index = {}
    print('plan', pin, 'views', len(tasks), 'exposures', sum(len(wanted(t[-1])) for t in tasks), flush=True)
    with ProcessPoolExecutor(max_workers=workers, initializer=init) as pool:
        for key, expected in pool.map(worker, tasks):
            index[key] = expected
            if len(index) % 10 == 0:
                print('verified', len(index), flush=True)
    publish(folder/'boxes-index.json', dict(plan=pin, views=index))
    print('index', digest((folder/'boxes-index.json').read_bytes()))


if __name__ == '__main__':
    run(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
