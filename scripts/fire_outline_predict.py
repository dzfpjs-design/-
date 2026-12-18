"""Seal native motion refinements before opening any historical reference boxes."""
import argparse
import math
import os
from pathlib import Path

import torch

from scripts import fire_outline_train as train
from scripts.fire_feature_gallery import valid
from scripts.fire_onset import fingerprint, read, require, serialize
from scripts.fire_outline_peaks import HOME, clips, seal, sha

PARTS = train.tiles.replay.PARTS


def check(rows, results):
    for row, pred in zip(rows, results, strict=True):
        require((row['key'], row['state']) == (pred['key'], pred['state']), 'Wrong exposure')
        require('training' not in row, 'Privileged crop')
        require(set(pred['scores']) <= set(train.net.METHODS), 'Unknown arm')
        require(row['state'] == 'ok' or not pred['scores'], 'Scored without history')
        for score in pred['scores'].values():
            require(math.isfinite(score['score']) and valid(score['box']), 'Invalid detection')


def freeze(root, pin):
    folder = root/HOME/'models'
    selected = read(folder/'selected.json', pin)
    plan = read(folder/'plan.json', selected['plan'])
    device = plan['device']
    require(plan == train.protocol(root, device), 'Input protocol changed')
    cutoffs = {}
    for name in train.net.METHODS:
        record = selected['winners'][name]
        step = record['epoch']
        require(record['plan'] == selected['plan'] and step in train.CHECKS and record['method'] == name,
                'Unexpected model')
        require(record == read(folder/name/f'{step}.json'), 'Wrong checkpoint')
        cutoffs[name] = record['calibration']['cutoff']
    return dict(selected=pin, cutoffs=cutoffs, device=device, code=sha(Path(__file__)))


def predict(root, pin):
    clips.init()
    torch.set_num_threads(2)
    home = root/HOME
    manifest = freeze(root, pin)
    plan = seal(home/'replay/plan.json', manifest)
    selected = read(home/'models/selected.json', pin)
    models = {name: train.restore(home/'models'/name, spec, manifest['device'])[0]
              for name, spec in selected['winners'].items()}
    require(set(models) == set(train.net.METHODS), 'Missing control or experiment')
    stamps = {}
    for part in PARTS:
        path = home/'replay'/f'{part}.json'
        rows = list(train.tiles.load(root, part))
        if path.exists():
            result = read(path)
            require(result['plan'] == plan and result['part'] == part, 'Stale predictions')
        else:
            result = dict(plan=plan, part=part, rows=train.net.predict(models, rows, manifest['device']))
        check(rows, result['rows'])
        stamps[part] = seal(path, result)
        print(part, len(rows), flush=True)
    print('frozen', fingerprint(serialize(stamps)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('selected')
    args = parser.parse_args()
    predict(args.root.resolve(), args.selected)
