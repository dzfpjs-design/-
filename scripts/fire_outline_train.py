"""Offline paired study. Thresholds and checkpoints use development data only."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import math
import os

import numpy as np
import torch

from scripts import fire_motion_train as fit, fire_outline_net as net, fire_outline_tiles as tiles
from scripts.fire_onset import read, require, serialize, fingerprint
from scripts.fire_outline_peaks import clips, DEV, seal, sha, HOME

CONTOURS = 'c8f48612325c8feadce9673ea7254c04daecd3579fcd09cd8ed76fa352c9d128'
TILES = '9e14957cd7fde5f7a74183854db75c90b9382b3c4e0eb957dba1f01d50c1a019'
SEED, STEPS, CHECKS = 48107, 32, (6, 12, 18, 24)
DRAW = {'early_core': 5, 'early': 5, 'late_core': 3, 'late': 5, 'hard': 7, 'background': 7}


def protocol(root, device):
    training, cache = [], {}
    for p in DEV + tiles.replay.PARTS:
        cache[p] = sha(root/HOME/'tiles'/p/'index.json')
        identity = fit.identities(clips.read(root, p)[0])
        for earlier in training:
            tiles.replay.disjoint(earlier, identity)
        if p in DEV:
            training.append(identity)
    require(fingerprint(serialize(cache)) == TILES, 'Changed native-resolution inputs')
    return dict(seed=SEED, steps=STEPS, checks=list(CHECKS), draw=DRAW, cache=TILES,
                contours=CONTOURS, torch=str(torch.__version__), device=device,
                scripts=[sha(Path(m)) for m in (__file__, net.__file__, net.bounds.__file__,
                         tiles.__file__, fit.__file__, fit.prior.__file__, clips.__file__)])


def labeled(root, part):
    require(part in ('train', 'valid'), 'No reference data from replay')
    rows = clips.maps.manifest(root, part, True)
    keep = fit.prior.eligible(rows)
    return {r['digest']: r for r in rows if r['digest'] in keep}


class Draw:
    def __init__(self, root):
        truth = labeled(root, 'train')
        marks = read(root/'样本库/labels/contours.json', CONTOURS)
        self.pools = {k: [] for k in DRAW}
        controls = []
        for row in tiles.load(root, 'train'):
            label = truth.get(row['key'])
            if not label or row['state'] != 'ok':
                continue
            if not label['box']:
                controls.append((row['peak']['score'], row['observed']['pixels']))
                continue
            region = row['training']
            box, core = net.target(label, region['rect'], marks.get(label['file']))
            kind = 'early' if label['t'] <= 60 else 'late'
            self.pools[kind + ('_core' if core is not None else '')].append((region['pixels'], box, core))
        for i, (_, x) in enumerate(sorted(controls, key=lambda t: -t[0])):
            self.pools['hard' if i < len(controls)//5 else 'background'].append((x, None, None))
        self.counts = {k: len(rows) for k, rows in self.pools.items()}
        require(all(self.counts.values()), 'Missing training stratum')

    def batch(self, seed, method):
        rng = np.random.default_rng(seed)
        x, y, z = [], [], []
        for name, count in DRAW.items():
            pool = self.pools[name]
            for idx in rng.integers(0, len(pool), count):
                pixels, box, core = pool[idx]
                args = (rng.random() < .5, rng.uniform(.86, 1.38), rng.uniform(-.14, .14, 2))
                x.append(net.features(pixels, *args, gain=rng.uniform(.75, 1.25)))
                edges, mask = net.transform(box, core, method == 'contour', *args)
                y.append(edges)
                z.append(mask)
        return tuple(np.stack(t) for t in (x, y, z))


def validation(root):
    truth = labeled(root, 'valid')
    rows, tags = [], []
    for p in ('valid', 'ridge'):
        for row in tiles.load(root, p):
            if p == 'valid' and row['key'] not in truth:
                continue
            tag = truth[row['key']] if p == 'valid' else {}
            tags.append((row['key'], tag.get('box'), tag.get('t'), p))
            rows.append(row)
    return rows, tags


def calibrate(predictions, tags, method):
    positive, limits = [], {'valid': [], 'ridge': []}
    for pred, (key, box, t, part) in zip(predictions, tags, strict=True):
        require(key == pred['key'], 'Misaligned calibration')
        estimate = pred['scores'].get(method)
        if box:
            require(part == 'valid' and t >= 0, 'Non-validation label')
            positive.append((t, estimate, fit.iou(box, estimate['box']) if estimate else 0.))
        elif estimate:
            limits[part].append(estimate['score'])
    require(positive and all(limits.values()), 'Incomplete calibration')
    cutoff = max(max(x) for x in limits.values())
    accepted = [(t, i) for t, p, i in positive if p and p['score'] > cutoff]
    hits = [t for t, i in accepted if i >= .5]
    rank = [sum(t <= 60 for t in hits), len(hits), sum(i for _, i in accepted),
            sum(i for t, _, i in positive if t <= 60), sum(i for _, _, i in positive)]
    return dict(cutoff=cutoff, rank=rank, positives=len(positive),
                control_peaks={k: len(v) for k, v in limits.items()})


def restore(folder, record, device):
    step = record['epoch']
    snapshot = fit.restore(folder/f'{step}.pt', record['checkpoint'])
    require((snapshot['epoch'], snapshot['plan'], snapshot['method']) ==
            (step, record['plan'], record['method']), 'Foreign weights')
    model = net.bounds.Bounds().to(device)
    model.load_state_dict(snapshot['weights'])
    return model, snapshot['optimizer']


def arm(folder, pin, method, sample, checks, device):
    torch.manual_seed(SEED)
    model = net.bounds.Bounds().to(device)
    records = []
    for epoch in range(1, CHECKS[-1]+1):
        meta = folder/f'{epoch}.json'
        if not meta.exists():
            break
        record = read(meta)
        require((record['plan'], record['epoch'], record['method']) == (pin, epoch, method),
                'Inconsistent step')
        if epoch in CHECKS:
            preds = read(folder/f'{epoch}-scores.json', record['scores'])
            require(calibrate(preds, checks[1], method) == record['calibration'], 'Changed cutoff')
        records.append(record)
    if records:
        model, state = restore(folder, records[-1], device)
    opt = torch.optim.AdamW(model.parameters(), lr=.002)
    if records:
        opt.load_state_dict(state)
    with ThreadPoolExecutor(5) as pool:
        for epoch in range(len(records)+1, CHECKS[-1]+1):
            torch.manual_seed(SEED + epoch)
            model.train()
            for group in opt.param_groups:
                group['lr'] = .002 * min(1., epoch/2) * (.1+.9*math.cos((epoch-1)*math.pi/(2*CHECKS[-1]))**2)
            seeds = range(SEED+epoch*STEPS, SEED+(epoch+1)*STEPS)
            total = 0
            for inputs in pool.map(lambda seed: sample.batch(seed, method), seeds):
                x, boxes, masks = (torch.from_numpy(a).to(device) for a in inputs)
                opt.zero_grad(set_to_none=True)
                loss = net.loss(model(x), boxes, masks)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 8.)
                opt.step()
                total += loss.detach()
            mean = float(total.cpu().item()) / STEPS
            require(math.isfinite(mean), 'Diverged')
            record = dict(plan=pin, method=method, epoch=epoch, loss=mean)
            path = folder/f'{epoch}.pt'
            if path.exists():
                os.replace(path, folder/f'{epoch}-{sha(path)}.orphan')
            record['checkpoint'] = fit.store(path, dict(**record, weights=model.state_dict(),
                                                        optimizer=opt.state_dict()))
            if epoch in CHECKS:
                estimates = net.predict({method: model}, checks[0], device)
                dest = folder/f'{epoch}-scores.json'
                if dest.exists():
                    os.replace(dest, folder/f'{epoch}-{sha(dest)}.orphan-scores')
                record.update(scores=seal(dest, estimates), calibration=calibrate(estimates, checks[1], method))
            seal(folder/f'{epoch}.json', record)
            records.append(record)
            print(method, epoch, round(mean, 3), record.get('calibration', ''), flush=True)
    best = max((r for r in records if 'calibration' in r), key=lambda r: r['calibration']['rank'])
    restore(folder, best, device)
    return best


def train(root, device):
    clips.init()
    torch.set_num_threads(2)
    folder = root/HOME/'models'
    plan = seal(folder/'plan.json', protocol(root, device))
    sample = Draw(root)
    checks = validation(root)
    print(sample.counts, len(checks[1]), flush=True)
    winners = {m: arm(folder/m, plan, m, sample, checks, device) for m in net.METHODS}
    print('selected', seal(folder/'selected.json', dict(plan=plan, counts=sample.counts, winners=winners)),
          flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--device', choices=('mps', 'cpu'), default='mps')
    args = parser.parse_args()
    train(args.root.resolve(), args.device)
