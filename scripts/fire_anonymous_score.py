"""Compare one displayed box per image with a proposal-only oracle, never an alarm rate."""
from collections import Counter
from io import BytesIO
from pathlib import Path
import argparse
import json
import os

import numpy as np

from scripts import fire_anonymous_geometry as study
from scripts.fire_onset import require

files, split = study.files, study.split
ARCHIVE = '52146c5751c3d9a774c181dae8808cea9bd58a83bc9321fa1c78cce14a575da4'
REFERENCE = '96328bc3cb52a7ebbfe14b0ab734a9e4b7514f860eac6f4a4d05e2df963c4590'


def measure(truth, proposals, peaks, selection):
    def match(box):
        return bool(study.boxes_iou(np.asarray(box), truth).max() >= .50)
    def head(box):
        return bool(box[4] >= .5 and match(box))
    # This ceiling uses a human label to pick the best box after inference.
    pool = proposals.reshape(-1, 5)
    overlap = np.maximum.reduce([study.boxes_iou(t, pool) for t in truth])
    usable = pool[overlap >= .5, 4]
    best = float(usable.max()) if len(usable) else -1.
    first, second = map(head, peaks)
    old = selection is not None and match(selection['box'])
    new = selection is not None and match(selection['refined'])
    require(bool(selection) == bool(peaks[:, 4].max() >= .5), 'Alarm set changed')
    return dict(images=1, primary=first, secondary=second, either=first or second,
                active=selection is not None, old=old, new=new, gain=new and not old,
                loss=old and not new, at_threshold=best >= .5, at_low=best >= .05,
                in_pool=best >= 0, primary_active=bool(peaks[0, 4] >= .5),
                primary_new=new and selection['arm'] == 0)


def transfer(root, weights):
    """Archived paired first-minute photos were never used for fitting this regressor."""
    folder = root/'原始候选核查/replay'
    labels = json.loads(files.checked(folder/'labels.json', REFERENCE))
    outputs = json.loads(files.checked(folder/'predictions.json', ARCHIVE))['outputs']
    by_key = {r['key']: r['sha'] for r in outputs}
    require(len(by_key) == len(labels) == 98, 'Wrong transfer set')
    by_group = {}
    count = Counter()
    for row in labels:
        blob = files.checked(folder/'raw'/(row['key']+'.npz'), by_key[row['key']])
        with np.load(BytesIO(blob), allow_pickle=False) as data:
            boxes = np.stack([data[k][np.argsort(-data[k][:, 4], kind='stable')[:study.predict.TOP]]
                              for k in study.predict.KINDS])
        # This archive contains only valid locations. The top valid proposal
        # is used for this transfer comparison, not as a signed alarm.
        top = boxes[:, 0]
        choice = study.decision(boxes, top, weights)
        if not row['boxes']:
            count['paired_controls'] += 1
            count['paired_active'] += int(choice is not None)
            continue
        group = by_group.setdefault(row['group'], set())
        stats = measure(np.asarray(row['boxes']), boxes, top, choice)
        count.update(stats)
        group.update(k for k, v in stats.items() if v)
    require(len(by_group) == 28 and count['images'] == count['paired_controls'] == 49,
            'Incomplete transfer set')
    return dict(images=dict(count), groups={k: sum(k in g for g in by_group.values())
                for k in ('images','active','old','new','at_threshold','at_low','in_pool')})


def run(root, pin):
    folder = root/split.HOME
    holdout = json.loads(files.checked(folder/'refined.json', pin))
    spec = json.loads(files.checked(folder/'geometry.json', holdout['model']))
    require(spec['code'] == files.digest(Path(study.__file__).read_bytes()) and
            spec['split'] == study.SPLIT, 'Model changed')
    near = study.load_split(folder)
    labels = study.labels(folder)
    records = list(study.inventory(folder, spec['source']))
    verify = {r['key'] for r, _, _ in records if r['edition'] == '1.0'}
    require(spec['train'] == sorted(verify) and not verify & near, 'Leakage')
    dev = study.fit((r, a, b, labels[r['key']]) for r, a, b in records if r['key'] in verify)
    require(dev == spec['weights'], 'Weights not reproducible from first release')
    results = {}
    test = ((r, a, b) for r, a, b in records if r['key'] not in verify)
    examples = {'gain': [], 'loss': []}
    for (r, boxes, peaks), saved in zip(test, holdout['rows'], strict=True):
        key, choice = r['key'], saved['result']
        require(saved['key'] == key and choice == study.decision(boxes, peaks, dev),
                'Prediction reproduction failed')
        targets = labels[key]
        stats = measure(targets, boxes, peaks, choice)
        size = (targets[:, 2:4]-targets[:, :2])*r['size']
        group = ('multiple' if len(targets) > 1 else
                 'small' if size.min() <= 20.000001 else 'large')
        for subset in ('edition2', 'similar' if key in near else 'distinct'):
            for name in (subset, subset+'/'+group):
                results.setdefault(name, Counter()).update(stats)
        if key not in near:
            for issue in examples:
                if stats[issue]:
                    examples[issue].append(key)
    report = dict(output=pin, implementation=files.digest(Path(__file__).read_bytes()),
                  counts=results, examples=examples, paired=transfer(root, dev))
    print('summary', files.seal(folder/'score.json', report))
    for k in ('edition2','distinct','distinct/small','distinct/large'):
        print(k, *(results[k][m] for m in ('images','active','old','new','gain','loss','in_pool')))
    print('paired', report['paired']['groups'])


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('output')
    args = cli.parse_args()
    run(args.root.resolve(), args.output)
