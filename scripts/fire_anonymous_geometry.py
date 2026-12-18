"""Bounded regression on local smoke candidates. Neither scores nor alarms are changed."""
from pathlib import Path
import argparse
import json
import os

import numpy as np

from scripts import fire_anonymous_predict as predict, fire_anonymous_split as split
from scripts.fire_onset import require

files = predict.files
SPLIT = '1df99541f3b8fcfae198db08be6619bca743cd9accc768925af4c88ae77f89e7'
RIDGE = 24.


def inventory(folder, pin):
    tables = folder/'predictions'
    batch = json.loads(files.checked(tables/'manifest.json', pin))
    require(json.loads(files.checked(tables/'plan.json', batch['plan'])) == predict.settings(split.SOURCE),
            'Different runtime or model')
    rows = predict.inputs(folder, split.SOURCE)
    for i, digest in zip(range(0, len(rows), predict.BLOCK), batch['parts'], strict=True):
        block = json.loads(files.checked(tables/f'{i}.json', digest))
        require(block['plan'] == batch['plan'] and block['path'] == f'{i}.npz', 'Wrong block')
        yield from predict.decode(tables, rows[i:i+predict.BLOCK], block)


def boxes_iou(box, boxes):
    widths = np.maximum(0., np.minimum(boxes[:, 2:4], box[2:4])-np.maximum(boxes[:, :2], box[:2]))
    inter = widths.prod(1)
    areas = (boxes[:, 2:4]-boxes[:, :2]).prod(1)
    return inter/np.maximum(1e-12, areas+(box[2:4]-box[:2]).prod()-inter)


def relative(box, candidates):
    size = box[2:4]-box[:2]
    other = candidates[:, 2:4]-candidates[:, :2]
    offset = (candidates[:, :2]-box[:2]+.5*(other-size))/size
    return np.column_stack([offset, np.log(other/size)])


def features(box, arm, proposals):
    size = box[2:4]-box[:2]
    items = [float(arm), float(box[4]), *np.log(size)]
    for region in proposals:
        agreement = boxes_iou(box, region)
        subset = region[(agreement >= .30) & (region[:, 4] >= .01)]
        if len(subset):
            weights = subset[:, 4].astype(np.float64)**2
            delta = relative(box, subset)
            items.extend([1., weights.max(), np.log1p(weights.sum()),
                          *np.average(delta, weights=weights, axis=0),
                          *np.sqrt(np.average(delta**2, weights=weights, axis=0))])
        else:
            items.extend([0.]*11)
    return np.asarray(items, dtype=np.float64)


def fit(cases):
    examples = []
    for row, proposals, peak, labels in cases:
        require(row['edition'] == '1.0', 'Withheld set cannot fit boundaries')
        for arm, box in enumerate(peak):
            if box[4] < .5:
                continue
            overlap = boxes_iou(box, labels)
            if overlap.max() >= .20:
                examples.append((features(box, arm, proposals), relative(box, labels[[overlap.argmax()]])[0]))
    require(len(examples) >= 30, 'Insufficient matched boxes')
    x, y = map(np.stack, zip(*examples, strict=True))
    mean = x.mean(0)
    spread = np.maximum(.05, x.std(0))
    basis = ((x-mean)/spread).clip(-4, 4)
    intercept = y.mean(0)
    weights = np.linalg.solve(basis.T@basis+RIDGE*np.eye(x.shape[1]), basis.T@(y-intercept))
    return dict(mean=mean.tolist(), spread=spread.tolist(), offset=intercept.tolist(),
                weights=weights.tolist(), examples=len(examples))


def adjust(box, arm, proposals, model):
    require(box[4] >= .5, 'Refinement cannot create a new signal')
    design = features(box, arm, proposals)
    delta = np.clip((design-model['mean'])/model['spread'], -4, 4)@model['weights']+model['offset']
    size = box[2:4]-box[:2]
    center = (box[:2]+box[2:4])/2+np.clip(delta[:2], -.20, .20)*size
    radius = np.exp(delta[2:].clip(-.40, .40))*size/2
    result = np.r_[center-radius, center+radius].clip(0., 1.)
    require(np.isfinite(result).all() and (result[2:] > result[:2]).all(), 'Invalid refinement')
    return result.tolist()


def decision(proposals, peaks, model):
    # Single view. Prefer the primary; a secondary match is only a location for review.
    for arm, box in enumerate(peaks):
        if box[4] >= .5:
            return dict(arm=arm, box=box[:4].tolist(), refined=adjust(box, arm, proposals, model))
    return None


def load_split(folder):
    data = json.loads(files.checked(folder/'split.json', SPLIT))
    require(data['source'] == split.SOURCE and data['script'] == files.digest(Path(split.__file__).read_bytes()),
            'Changed holdout')
    return set(data['near'])


def labels(folder):
    rows = json.loads(files.checked(folder/'labels.json', split.LABELS))['rows']
    inventory_rows = predict.inputs(folder, split.SOURCE)
    require([x['key'] for x in rows] == [t['key'] for t in inventory_rows], 'Mismatched labels')
    return {r['key']: np.asarray(r['truth'], dtype=np.float64) for r in rows}


def train_and_predict(folder, pin):
    close = load_split(folder)
    records = list(inventory(folder, pin))
    train_keys = {r['key'] for r, _, _ in records if r['edition'] == '1.0'}
    dev = {k: v for k, v in labels(folder).items() if k in train_keys}
    require(len(dev) == 730 and not train_keys & close, 'Mixed editions')
    weights = fit((r, a, b, dev[r['key']]) for r, a, b in records if r['key'] in dev)
    model = files.seal(folder/'geometry.json', dict(source=pin, split=SPLIT, train=sorted(dev),
                       weights=weights, code=files.digest(Path(__file__).read_bytes())))
    out = [dict(key=r['key'], result=decision(a, b, weights)) for r, a, b in records if r['key'] not in dev]
    require(len(out) == 2189 and close <= {r['key'] for r in out}, 'Incomplete predictions')
    print('fitted', weights['examples'], 'examples')
    print('output', files.seal(folder/'refined.json', dict(model=model, rows=out)))


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('manifest')
    args = cli.parse_args()
    train_and_predict(args.root.resolve()/split.HOME, args.manifest)
