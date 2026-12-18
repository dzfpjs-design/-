"""Single-exposure diagnostic on external RGB clips with no trustworthy camera clock.

Retain source groups. Never infer a fire start, synthetic capture time, temperature
or camera-day rate from filenames or paired display images.
"""
import argparse
import csv
from io import StringIO
import math
import os
from pathlib import Path

import cv2
import onnxruntime

from generic_agents import smoke_detector
from scripts import fire_feature_maps as files, fire_single_crop as detail, fire_fesb_single as single
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_onset import require, fingerprint, read
from scripts.fire_onset_rank import iou

INVENTORY = '9e14a462685ba5e0b2c22ec20b7e310c56d725a79f17603192fc8ba3e2c53cba'
FOLDER = '弱烟候选外部资料-1218'
GROUPS = ('WSDataset-v7/sequence-01', 'WSDataset-v7/sequence-68', 'RGBT-3M-v1/video5')


def samples(folder):
    data = files.checked(folder/'manifest.csv', INVENTORY)
    index = {x['path']: x['sha256'] for x in csv.DictReader(StringIO(data.decode()))}
    seen = set()
    for group in GROUPS:
        kind = 'rgb' if group.startswith('RGBT') else 'images'
        for name in sorted(p for p in index if p.startswith(f'{group}/{kind}/') and p.endswith('.jpg')):
            key = index[name]
            stem = Path(name).stem
            label = f'{group}/labels/{stem}.txt'
            require(key not in seen and label in index, 'Repeated image or missing annotation')
            seen.add(key)
            raw = files.checked(folder/name, key)
            pair = None
            if kind == 'rgb':
                thermal = f'{group}/thermal/{stem}.jpg'
                pair = index[thermal]
                aligned = smoke_detector._decode(files.checked(folder/thermal, pair))
                require(aligned.shape[:2] == (480, 640), 'Bad paired image dimensions')
            yield group, stem, key, raw, pair, label, index[label]
    require(len(seen) == 44, 'Incomplete sample inventory')


def infer(model, raw):
    image = smoke_detector._decode(raw)
    height, width = image.shape[:2]
    first = model.primary(image)
    other = model.secondary(image)
    candidate = single.propose(dict(primary=first, secondary=other))
    checked = None
    if candidate:
        region = detail.window(candidate, width, height)
        x, y, w, h = region
        score, local = model.primary(image[y:y+h, x:x+w])
        result = dict(score=score, box=detail.project((width, height), region, local))
        if detail.accepted(candidate, result):
            checked = result['box']
    return dict(primary=first, secondary=other, tried=bool(candidate), recovered=checked,
                shape=[width, height], pixels=fingerprint(image.tobytes()))


def boxes(raw):
    targets = []
    for line in raw.decode().splitlines():
        if not line.strip():
            continue
        tag, x, y, w, h = map(float, line.split())
        require(tag == 0 and all(map(math.isfinite, (x, y, w, h))) and w > 0 and h > 0, 'Not a smoke box')
        a, b, c, d = x-w/2, y-h/2, x+w/2, y+h/2
        require(min(a, b) >= -1e-5 and max(c, d) <= 1.00001, 'Invalid normalized box')
        targets.append([max(0., a), max(0., b), min(1., c), min(1., d)])
    require(targets, 'Missing reference smoke')
    return targets


def evaluate(detection, targets):
    m = {}
    for name in ('primary', 'secondary'):
        score, box = detection[name]
        m[name] = box if score >= .5 else None
    m['assisted'] = m['primary'] or detection['recovered']
    metrics = {}
    for name, box in m.items():
        overlap = max(iou(box, t) for t in targets)
        center = bool(box and any(a <= (box[0]+box[2])/2 <= c and b <= (box[1]+box[3])/2 <= d
                                  for a, b, c, d in targets))
        metrics[name] = dict(proposed=bool(box), inside=center, located=overlap >= .5, overlap=overlap)
    return metrics


def run(root):
    folder = root/FOLDER
    dest = root/'首烟轮廓/外部单帧'
    model = smoke_detector.SmokeDetector(os.environ['GA_SMOKE_PRIMARY_ONNX'], os.environ['GA_SMOKE_SECONDARY_ONNX'],
                                         primary_sha256=PRIMARY, secondary_sha256=SECONDARY)
    spec = files.seal(dest/'plan.json', dict(source=INVENTORY, primary=PRIMARY, secondary=SECONDARY,
                      threshold=.5, cv=cv2.__version__, runtime=onnxruntime.__version__,
                      scripts=[fingerprint(Path(f).read_bytes()) for f in
                               (__file__, smoke_detector.__file__, detail.__file__, single.__file__)]))
    frames = list(samples(folder))
    path = dest/'predictions.json'
    if path.exists():
        frozen = read(path)
        require(frozen['plan'] == spec, 'Different model or input')
    else:
        frozen = dict(plan=spec, rows=[dict(group=g, frame=s, key=k, pair=p, **infer(model, raw))
                                        for g, s, k, raw, p, _, _ in frames])
    pin = files.seal(path, frozen)
    report = []
    for (g, s, k, _, p, name, digest), item in zip(frames, read(path, pin)['rows'], strict=True):
        require((g, s, k, p) == (item['group'], item['frame'], item['key'], item['pair']), 'Bad pairing')
        require(item['shape'] == ([640, 480] if p else [640, 640]), 'Wrong image geometry')
        truth = boxes(files.checked(folder/name, digest))
        report.append(dict(group=g, frame=s, key=k, label=digest, targets=len(truth),
                           checked=item['tried'], metrics=evaluate(item, truth)))
    for g in GROUPS:
        rows = [r for r in report if r['group'] == g]
        counts = {m: [sum(r['metrics'][m][k] for r in rows) for k in ('proposed', 'inside', 'located')]
                  for m in ('primary', 'secondary', 'assisted')}
        print(g, len(rows), 'checked', sum(r['checked'] for r in rows), counts, flush=True)
    print(files.seal(dest/'score.json', dict(predictions=pin, rows=report)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    run(parser.parse_args().root.resolve())
