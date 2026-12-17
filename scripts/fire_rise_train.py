"""Recoverable training with development cameras only and a frozen independent cutoff."""
import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_rise as model, fire_rise_inputs as data
from scripts.fire_onset import read, lock, require, serialize, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_plume_train import ensure_split

SEED = 32849
STEPS = 52
EPOCHS = 40


def eligible(rows):
    initial = {}
    for row in rows:
        day = row['event']
        initial[day] = min(initial.get(day, float('inf')), row['stamp']-row['t'])
    return {r['digest'] for r in rows if (r['t'] >= 0 and r.get('box'))
            or (not r.get('box') and r['stamp'] <= initial[r['event']]-300)}


def training_data(root, dest, key):
    require(key in ('train', 'valid'), 'No evaluation pixels in development')
    src, rows = data.source(root, key)
    folder = dest/'dev'/key
    require(read(folder/'schema.json') == data.spec(rows), 'Different preprocessing')
    allow = eligible(rows)
    cached = read(folder/'index.json')
    require([x['key'] for x in cached] == [x['digest'] for x in rows], 'Wrong frame order')
    ids = {x['key']: x for x in cached}
    def load(seq):
        valid = []
        for i, row in enumerate(seq):
            require(data.plume.file_sha(src/row['file']) == row['digest'], 'Source changed')
            item = ids[row['digest']]
            if row['digest'] not in allow or item['status'] != 'ok':
                continue
            if key == 'valid' and row['site'] not in ('bl', 'mg'):
                continue
            refs = data.history(seq, i)
            require(refs and item['refs'] == [seq[k]['digest'] for k in refs], 'Wrong references')
            blob = (folder/(item['key']+'.bin')).read_bytes()
            require(fingerprint(blob) == item['sha'], 'Invalid feature data')
            image = np.frombuffer(blob, dtype=np.uint8).reshape(data.H, data.W, data.C)
            valid.append((row, image))
        return valid
    with ThreadPoolExecutor(8) as pool:
        return [v for group in pool.map(load, data.plume.partition(rows)) for v in group]


@torch.inference_mode()
def predict(net, images, device, batch_size=4):
    net.eval()
    out = []
    for k in range(0, len(images), batch_size):
        batch = np.stack(images[k:k+batch_size])
        out.extend(model.candidates(net(model.tensor(batch, device))))
    return out


def calibrate(validation, outputs):
    # Choose a threshold above all development controls. Quantify false
    # positives afresh on other cameras and long observations.
    values = [(row, candidates[0]) for (row, _), candidates in zip(validation, outputs, strict=True)]
    cutoff = max(v['score'] for r, v in values if not r.get('box')) + 1.e-5
    positive = [(r['t'], v['score'], iou(v['box'], r['box'])) for r, v in values if r.get('box')]
    require(positive, 'Missing validation boxes')
    early = sum(int(t <= 60 and s > cutoff and val >= .5) for t, s, val in positive)
    total = sum(int(s > cutoff and val >= .5) for t, s, val in positive)
    soft = sum(val for _, s, val in positive if s > cutoff)
    return dict(cutoff=cutoff, early=early, total=total, soft=soft,
                rank=[early+total, early, soft], positives=len(positive), controls=len(values)-len(positive))


def code():
    return {Path(m).name: data.plume.file_sha(Path(m)) for m in
            (__file__, model.__file__, data.__file__, data.plume.__file__)}


def save(path, state):
    tmp = path.with_suffix('.partial')
    torch.save(state, tmp)
    tmp.replace(path)


def frozen(dest, device):
    folder = dest/'train'
    winner, spec = read(folder/'model.json'), read(folder/'protocol.json')
    params = folder/('epoch-%d.pt' % winner['epoch'])
    require(winner['plan'] == fingerprint(serialize(spec)) and spec['code'] == code()
            and winner['weights'] == data.plume.file_sha(params), 'Different rise model')
    net = model.Rise()
    net.load_state_dict(torch.load(params, weights_only=True, map_location='cpu'))
    return net.eval().to(device), winner


def train(root, dest, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    torch.manual_seed(SEED)
    folder = dest/'train'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    protocol = dict(code=code(), seed=SEED, device=device, epochs=EPOCHS, steps=STEPS,
                    pytorch=str(torch.__version__),
                    inputs={k: data.plume.file_sha(dest/'dev'/k/'index.json') for k in ('train','valid')})
    lock(folder/'protocol.json', protocol)
    sha = fingerprint(serialize(protocol))
    if (folder/'model.json').exists():
        frozen(dest, device)
        print('Already frozen')
        return
    train_set, valid = [training_data(root, dest, k) for k in ('train', 'valid')]
    ensure_split([v[0] for v in train_set], [v[0] for v in valid])
    patches = model.Patches(train_set)
    print('train early / later / control, valid total', len(patches.early), len(patches.other),
          len(patches.pre), len(valid), flush=True)
    net = model.Rise().to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=.0018, weight_decay=.015)
    state_file = folder/'last.pt'
    history, best = [], None
    if state_file.exists():
        state = torch.load(state_file, weights_only=True, map_location='cpu')
        require(state['plan'] == sha, 'Changed training plan')
        net.load_state_dict(state['net'])
        opt.load_state_dict(state['optimizer'])
        history, best = state['history'], state['best']
    with ThreadPoolExecutor(5) as pool:
        for epoch in range(len(history)+1, EPOCHS+1):
            t0 = time.monotonic()
            net.train()
            lr = .0016*min(1., epoch/3)*(.08 + .92*np.cos((epoch-1)*np.pi/(2*EPOCHS))**2)
            for group in opt.param_groups:
                group['lr'] = float(lr)
            total = 0
            for imgs, truth in pool.map(patches.batch, range(SEED+epoch*STEPS, SEED+(epoch+1)*STEPS)):
                opt.zero_grad(set_to_none=True)
                loss = model.objective(net(model.tensor(imgs, device)), torch.from_numpy(truth).to(device))
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), 8.)
                opt.step()
                total = total + loss.detach()
            value = float(total.cpu().item())/STEPS
            require(np.isfinite(value), 'Divergent weights')
            info = dict(epoch=epoch, loss=value)
            if epoch % 2 == 0:
                report = calibrate(valid, predict(net, [v[1] for v in valid], device))
                info['report'] = report
                if best is None or report['rank'] > best['rank']:
                    path = folder/('epoch-%d.pt' % epoch)
                    save(path, net.state_dict())
                    best = dict(epoch=epoch, weights=data.plume.file_sha(path), plan=sha, **report)
            history.append(info)
            save(state_file, dict(net=net.state_dict(), optimizer=opt.state_dict(), history=history,
                                  plan=sha, best=best))
            print(epoch, round(value, 3), round(time.monotonic()-t0, 2), info.get('report', {}).get('total', '-'),
                  best['epoch'] if best else '-', flush=True)
    lock(folder/'training.json', history)
    lock(folder/'model.json', best)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('--device', default='mps', choices=['mps', 'cpu', 'cuda'])
    args = p.parse_args()
    train(args.root, args.out, args.device)
