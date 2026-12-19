"""Offline, one-region smoke ranking. Never change a camera alarm or admit a new review."""
import argparse
from collections import Counter
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from scripts import fire_anonymous_geometry as study, fire_early_path as path
from scripts.fire_bench import _read, checksum, save
from scripts.fire_onset import require

# Freeze a small list for each head before reading any location labels.
LIMIT = 64
STEPS = 100
RIDGE = .04


def features(proposals):
    """Normalized geometry, score and local agreement only, no camera or incident identity."""
    require(proposals.shape == (2, LIMIT, 5) and np.isfinite(proposals).all()
            and np.all((proposals >= 0) & (proposals <= 1))
            and np.all(np.diff(proposals[..., 4], axis=1) <= 0), 'Bad proposal list')
    boxes = proposals.reshape(-1, 5).astype(np.float64)
    size = boxes[:, 2:4] - boxes[:, :2]
    require(np.all(size > 0), 'Invalid proposal size')
    arm = np.repeat([0., 1.], LIMIT)
    rank = np.tile(np.arange(LIMIT), 2)
    confidence = boxes[:, 4]
    w, h = np.log(np.maximum(size.T, 1e-6))
    values = [confidence, np.log(confidence + 1e-6), np.log1p(rank), w, h, abs(w-h)]
    area = size.prod(axis=1)
    for head in proposals:
        common = np.minimum(boxes[:, None, 2:4], head[:, 2:4]) - np.maximum(boxes[:, None, :2], head[:, :2])
        overlap = np.maximum(common, 0).prod(axis=2)
        union = area[:, None] + (head[:, 2:4].astype(float) - head[:, :2]).prod(axis=1) - overlap
        iou = overlap / union
        weighted = iou * head[:, 4]
        values.extend([iou[:, 0], iou.max(axis=1), weighted.max(axis=1), weighted.sum(axis=1),
                       np.log(weighted.max(axis=1)+1e-6), (iou >= .5).mean(axis=1)])
    x = np.column_stack(values)
    return np.column_stack([arm, x, arm[:, None]*x])


def overlap(proposals, truth):
    return np.maximum.reduce([study.boxes_iou(t, proposals.reshape(-1, 5)) for t in truth])


def fit(training):
    """One equal-weight vote per photo with a reachable box; fit a conditional softmax."""
    xs, ys = [], []
    for record, proposals, truth in training:
        require(record['edition'] == '1.0', 'Evaluation input in training')
        x = features(proposals)
        iou = overlap(proposals, truth)
        if iou.max() < .5:
            continue
        target = np.where(iou >= .5, iou**4, 0.)
        xs.append(x)
        ys.append(target / target.sum())
    require(len(xs) > 0, 'No matching proposals')
    x, y = np.stack(xs), np.stack(ys)
    scale = np.maximum(x.std(axis=(0, 1)), .01)
    x = (x - x.mean(axis=1, keepdims=True)) / scale
    weights = np.zeros(x.shape[-1])
    for step in range(STEPS):
        logits = x @ weights
        p = np.exp(logits - logits.max(axis=1, keepdims=True))
        p /= p.sum(axis=1, keepdims=True)
        gradient = np.einsum('ij,ijk->k', p-y, x) / len(x)
        weights -= (.12 / (1 + step/40)) * (gradient + RIDGE * weights)
    require(np.isfinite(weights).all(), 'Invalid fit')
    return len(x), weights / scale


def choose(proposals, peaks, weights):
    pool = proposals[:, :LIMIT]
    scores = features(pool) @ weights
    winner = int(scores.argmax())
    # Oracle-free. The two forced choices are diagnostic only. Same-alert
    # comparison replaces a region only when there already is one.
    ranked = pool.reshape(-1, 5)[winner]
    current = next((p for p in peaks if p[4] >= .5), None)
    return dict(primary=peaks[0, :4].tolist(), secondary=peaks[1, :4].tolist(),
                current=current[:4].tolist() if current is not None else None,
                ranked=ranked[:4].tolist(), head=winner//LIMIT, rank=winner%LIMIT+1)


def tally(pairs):
    result = Counter()
    for record, truth in pairs:
        result['photos'] += 1
        hits = {k:path.aligned(record[k], truth) for k in ('primary','secondary','current','ranked')}
        result.update({k:int(v) for k,v in hits.items()})
        if record['current'] is not None:
            result['offered'] += 1
            result['ranked_if_offered'] += hits['ranked']
            result['new'] += hits['ranked'] and not hits['current']
            result['lost'] += hits['current'] and not hits['ranked']
    return dict(result)


def run_archive(folder, pin, dest):
    close = study.load_split(folder)
    records = list(study.inventory(folder, pin))
    train = [(r, a[:, :LIMIT]) for r,a,_ in records if r['edition']=='1.0']
    other = [(r,a,b) for r,a,b in records if r['edition']=='2.0']
    train_ids = {r['key'] for r,_ in train}
    require(len(train_ids)==730 and len(other)==2189 and not train_ids & close, 'Changed split')
    labels = study.labels(folder)
    seen, weights = fit((r, a, labels[r['key']]) for r,a in train)
    model = study.files.seal(dest/'weights.json', dict(source=pin, fit=seen, split=study.SPLIT,
        steps=STEPS, ridge=RIDGE, limit=LIMIT, weights=weights.tolist(), code=checksum(Path(__file__).read_bytes())))
    predictions = {r['key']:choose(a, b, weights) for r,a,b in other}
    require(len(predictions)==2189 and close <= predictions.keys() and not train_ids & predictions.keys(),
            'Overlapping or incomplete evaluation')
    study.files.seal(dest/'evaluation.json', dict(model=model, predictions=predictions))
    remaining = [(r, labels[r['key']]) for r,_,_ in other if r['key'] not in close]
    small = [(r,y) for r,y in remaining if len(y)==1 and
             min((y[0,2:4]-y[0,:2])*np.asarray(r['size'])) <= 20.0001]
    require(len(remaining)==802 and len(small)==339, 'Changed reference set')
    report = dict(trained=seen)
    for name, group in [('all', [(r,labels[r['key']]) for r,_,_ in other]),
                        ('different', remaining), ('small', small)]:
        report[name] = tally((predictions[r['key']], y.tolist()) for r,y in group)
    print(report, flush=True)
    save(dest/'anonymous-report.json', report)
    return weights, model

def early(root, dest, sealed, annotations, model, weights):
    from PIL import Image
    from generic_agents.fire_compute import load_detector
    from generic_agents.instance_live_video_runner import picture
    from generic_agents.smoke_detector import _decode
    source = root/'连续视频/网关逐帧复核/stills'
    plan, selected = path.points(source, sealed, root/'告警时刻复核/frames.json', annotations)
    detector = load_detector(plan['provider'])
    require([detector.primary.digest, detector.secondary.digest]==plan['models'], 'Wrong model pair')
    predictions = []
    for filename, row, saved in selected:
        raw = _read(root, dict(file=filename, sha256=row['key']))
        with Image.open(BytesIO(raw)) as image:
            jpeg = picture(SimpleNamespace(width=image.width, height=image.height,
                                          to_image=lambda:image.convert('RGB')))
        require(checksum(jpeg)==saved['jpeg'], 'Changed gateway image')
        image = _decode(jpeg)
        boxes, peaks = zip(*(study.predict.proposal(image, d) for d in
                             (detector.primary, detector.secondary)), strict=True)
        for name, peak in zip(('primary','secondary'), peaks, strict=True):
            require(abs(peak[4]-saved[name]) < 1e-4, 'Changed model output')
        predictions.append(dict(key=row['key'], **choose(np.stack(boxes), np.stack(peaks), weights)))
    study.files.seal(dest/'early.json', dict(weights=model, source=sealed, predictions=predictions))
    report = {}
    for name, stop in [('first',60), ('inclusive',61)]:
        groups = {}
        for (_, row, _), result in zip(selected, predictions, strict=True):
            require(row['key']==result['key'], 'Wrong exposure')
            if row['t'] < stop:
                groups.setdefault(row['group'], []).append((result, row['truth']))
        report[name] = dict(groups=len(groups))
        for method in ('primary', 'secondary', 'current', 'ranked'):
            report[name][method] = sum(any(path.aligned(r[method], truth) for r,truth in series)
                                       for series in groups.values())
    save(dest/'early-report.json', report)
    print(report)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('dest', type=Path)
    cli.add_argument('--archive', required=True)
    cli.add_argument('--sealed', required=True)
    cli.add_argument('--annotations', required=True)
    args = cli.parse_args()
    root = args.root.resolve()
    weights, model = run_archive(root/study.split.HOME, args.archive, args.dest)
    early(root, args.dest, args.sealed, args.annotations, model, weights)
