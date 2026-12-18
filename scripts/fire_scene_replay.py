"""Seal proposals and thresholds before joining event dates, timing and annotations."""
import os
from pathlib import Path
import sys

import numpy as np

from scripts import fire_scene_rank as rank
from scripts.fire_onset import require, read, fingerprint
from scripts.fire_onset_rank import iou

RUN = '5adff0f61e3ec0bad22a3a5a6f67e1de09c122880c2333e733b1d98d99e6fe95'
MODEL = '3e6c3d97efd79ca61af36371276d65c7035ff13780035f9a5a2fe76df79deb3d'
PRIMARY = 'joint_primary'
seal = rank.archive.seal


def fixed(center, size):
    w, h = size
    x, y = center
    return [max(0., x-w/2), max(0., y-h/2), min(1., x+w/2), min(1., y+h/2)]


def constant_size(samples):
    """One independent size prior for early plumes, without using test or tuning boxes."""
    refs = []
    for peaks, box, t in samples:
        if not box or not 0 <= t <= 60:
            continue
        l, top, r, b = box
        keep = [p['center'] for p in peaks if l <= p['center'][0] <= r and top <= p['center'][1] <= b]
        if keep:
            refs.append((keep[0], box))
    require(refs, 'No positive development images')
    def objective(size):
        values = [iou(fixed(c, size), b) for c, b in refs]
        return sum(v >= .5 for v in values), sum(values)
    choices = [(w/512, h/384) for w in range(4, 49) for h in range(4, 37)]
    return max(choices, key=objective)


def apply(guesses, models, size):
    result = {}
    for method in rank.METHODS:
        pred = guesses[method]
        for limit, item in models[method]['calibration']['thresholds'].items():
            keep = pred and pred['score'] > item['cutoff']
            result[method+'_'+limit] = pred['box'] if keep else None
            result[method+'_fixed_'+limit] = fixed(pred['center'], size) if keep else None
    return result


def infer(root, dest):
    index = read(dest/'model.json', MODEL)
    require(index['protocol'] == rank.protocol(), 'Ranker or development set changed')
    models = index['models']
    prior = constant_size(rank.development(root, dest)[0])
    spec = dict(exposures=RUN, model=MODEL, script=fingerprint(Path(__file__).read_bytes()),
                size=prior, primary=PRIMARY)
    policy = seal(dest/'policy.json', spec)
    trees = {k: read(dest/(k+'.json'), item['pin']) for k, item in models.items()}
    records = rank.frames(root, dest, rank.archive.REPLAY, RUN)
    from itertools import islice
    output = {}
    while batch := list(islice(records, 768)):
        inp = [p for _, _, p in batch]
        results = {m: rank.predict(trees[m], inp) for m in trees}
        for i, (_, item, peaks) in enumerate(batch):
            key = item['digest']
            require(key not in output, 'Duplicate inference result')
            guesses = {m: result[i] for m, result in results.items()}
            output[key] = dict(guesses=guesses, centers=[p['center'] for p in peaks],
                               active=apply(guesses, models, prior))
        print(len(output), flush=True)
    print(seal(dest/'sealed.json', dict(policy=policy, outputs=output)), flush=True)


def diagnostic(rows, output):
    from collections import Counter
    grouped = {}
    for r in rows:
        if not r['truth'] or not 0 <= r['t'] <= 60:
            continue
        g = grouped.setdefault(r['group'], set())
        def inside(c):
            return any(l <= c[0] <= a and t <= c[1] <= b for l, t, a, b in r['truth'])
        item = output[r['key']]
        if any(map(inside, item['centers'])):
            g.add('any_center')
        for method, p in item['guesses'].items():
            if p and inside(p['center']):
                g.add(method+'_center')
            if p and any(iou(p['box'], b) >= .5 for b in r['truth']):
                g.add(method+'_box')
    counts = Counter(key for keys in grouped.values() for key in keys)
    return dict(groups=len(grouped), **counts)


def evaluate(root, dest, pin):
    from scripts import fire_plume_metrics as report, fire_sprout_sizes as sizes
    data = read(dest/'sealed.json', pin)
    spec = read(dest/'policy.json', data['policy'])
    require(spec['exposures'] == RUN and spec['model'] == MODEL and spec['primary'] == PRIMARY
            and spec['script'] == fingerprint(Path(__file__).read_bytes()), 'Incorrect report protocol')
    outputs = data['outputs']
    predictions = {k: rec['active'] for k, rec in outputs.items()}
    metrics = report.score(root, predictions)
    events, _ = report.join(root)
    result = dict(metrics=metrics, input=pin, size=sizes.score(root, predictions),
                  diagnostic=diagnostic(events, outputs))
    print(seal(dest/'evaluation.json', result))
    for name, item in [('base', metrics['base']), *metrics['combined'].items()]:
        print(name, *(item[key] for key in ('early_hits', 'strict', 'center_hits', 'silent_hits',
                                             'hits', 'prior', 'added_frames', 'new_spans')))
    print(result['diagnostic'])


if __name__ == '__main__':
    os.umask(0o077)
    root, dest = (Path(x).resolve() for x in sys.argv[1:3])
    if len(sys.argv) == 3:
        infer(root, dest)
    elif len(sys.argv) == 4:
        evaluate(root, dest, sys.argv[3])
    else:
        raise SystemExit('Expected archive, destination and optional sealed result digest')
