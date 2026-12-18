"""Replay on photographed data only. Commit all scores before matching test labels."""
import argparse
import math
import os
from pathlib import Path

import torch

from scripts import fire_signature_train as trial
from scripts.fire_onset import fingerprint, read, require, serialize
from scripts.fire_feature_gallery import valid

old = trial.old
PARTS = old.tiles.replay.PARTS


def validate(rows, results):
    for frame, result in zip(rows, results, strict=True):
        require('training' not in frame and (frame['key'], frame['state']) ==
                (result['key'], result['state']), 'Invalid crop or exposure order')
        require(set(result['scores']) <= set(trial.ARMS), 'Unexpected estimator')
        require(frame['state'] == 'ok' or not result['scores'], 'Unobserved smoke')
        for p in result['scores'].values():
            require(math.isfinite(p['score']) and valid(p['box']), 'Invalid prediction')


def freeze(root, pin):
    work = root/trial.HOME/'models'
    data = read(work/'selected.json', pin)
    plan = read(work/'plan.json', data['plan'])
    device = plan['parent']['device']
    require(plan == trial.protocol(root, device), 'Changed training inputs')
    cutoffs = {}
    for method in trial.ARMS:
        path = work/method
        best = data['winners'][method]
        table = [read(path/f'{i}.json') for i in old.CHECKS]
        for i, record in zip(old.CHECKS, table, strict=True):
            require((record['method'], record['epoch'], record['plan']) == (method, i, data['plan']),
                    'Inconsistent training step')
        require(best == max(table, key=lambda r: r['calibration']['rank']), 'Changed selection')
        cutoffs[method] = best['calibration']['cutoff']
    return dict(selected=pin, code=old.sha(Path(__file__)), device=device, cutoffs=cutoffs)


def predict(root, pin):
    old.clips.init()
    torch.set_num_threads(2)
    home = root/trial.HOME
    settings = freeze(root, pin)
    proof = old.seal(home/'replay/plan.json', settings)
    selected = read(home/'models/selected.json', pin)
    models = {k: old.restore(home/'models'/k, selected['winners'][k], settings['device'])[0]
              for k in trial.ARMS}
    stamps = {}
    for part in PARTS:
        path = home/'replay'/f'{part}.json'
        frames = list(old.tiles.load(root, part))
        if path.exists():
            out = read(path)
            require(out['plan'] == proof and out['part'] == part, 'Stale replay')
        else:
            out = dict(part=part, plan=proof, rows=old.net.predict(models, frames, settings['device']))
        validate(frames, out['rows'])
        stamps[part] = old.seal(path, out)
        print(part, len(frames), flush=True)
    print('frozen', fingerprint(serialize(stamps)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('selected')
    args = cli.parse_args()
    predict(args.root.resolve(), args.selected)
