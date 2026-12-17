"""Offline replay of the Sage SmokeyNet ONNX plugin. No endpoint or label input to the model."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import time

from PIL import Image
import numpy as np

from scripts.fire_sage_onnx import check, session, PIN


CA_PIN = '30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc'
FR_PIN = 'e3892ae81eac56873a5205926358dee40e081384ca868fa3e9c24f4f20150761'
FR50_PIN = '8ed5730e135044c01135d4e2360eb585c3ed3c414545b1ac212489df2c7ac40f'
THRESHOLD = .9
SIZE = (1856, 1392)
TILES = [(x*204, 352+y*204) for y in range(5) for x in range(9)]
ENGINE = None


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def save(path, value, sealed=False):
    if sealed and path.exists():
        check(json.loads(path.read_bytes()) == value, 'Locked output differs: '+path.name)
        return
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False))
    tmp.replace(path)


@lru_cache(maxsize=4)
def resize(path, digest, size):
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == digest, 'Image changed')
    with Image.open(BytesIO(raw)) as im:
        check(im.format == 'JPEG' and im.size == size and im.width*im.height <= 16000000, 'Image size')
        return np.asarray(im.convert('RGB').resize(SIZE))


def pair(current, prior):
    """Current image first. The official ONNX input is double before a Cast."""
    x = np.empty((1, 45, 2, 3, 224, 224), dtype=np.float64)
    for side, im in enumerate((current, prior)):
        for index, (left, top) in enumerate(TILES):
            x[0,index,side] = im[top:top+224,left:left+224].transpose(2,0,1)
    x /= 255.
    x -= .5
    x /= .5
    return x


def box(index):
    left, top = TILES[index]
    return [left/1856, top/1392, (left+224)/1856, (top+224)/1392]


def init(model):
    global ENGINE
    ENGINE, _ = session(model)


def infer(task):
    root, item, previous = task
    def image(row):
        path = (root/row['file']).resolve()
        check(path.is_relative_to(root), 'Image path')
        return resize(path, row['digest'], tuple(row['size']))
    x = pair(image(item), image(previous))
    t = time.monotonic()
    result = ENGINE.run(['output'], {'input':x})[0]
    check(result.shape == (1,45,1) and np.isfinite(result).all(), 'Invalid output')
    scores = 1./(1.+np.exp(-result.reshape(45)))
    hits = np.flatnonzero(scores > THRESHOLD).tolist()
    best = int(np.argmax(scores))
    return dict(scores=scores.tolist(), response=bool(hits), regions=[box(i) for i in hits],
                best=box(best) if hits else None, peak=float(scores[best]),
                elapsed=round(time.monotonic()-t, 4))


def select(rows, mode):
    groups = defaultdict(list)
    for row in rows:
        groups[row['group']].append(row)
    out = []
    for group, batch in sorted(groups.items()):
        unique = {r['stamp'] for r in batch}
        check(len(unique) == len(batch), 'Duplicate camera time')
        for r in sorted(batch, key=lambda q:q['stamp']):
            if not r.get('target',True):
                continue
            if mode == 'first' and not 0 <= r['t'] <= 60:
                continue
            if mode == 'window' and not -300 <= r['t'] <= 600:
                continue
            candidates = [b for b in batch if 48 <= r['stamp']-b['stamp'] <= 72 and b['size']==r['size']
                          and b['digest'] != r['digest'] and b['site']==r['site']]
            previous = min(candidates, key=lambda q: (abs(r['stamp']-q['stamp']-60),q['stamp']), default=None)
            out.append((r,previous))
    return out


def evaluate_inputs(inputs, mode):
    data = inputs.read_bytes()
    sha = sha256(data).hexdigest()
    records = json.loads(data)
    if mode in ('first','window'):
        check(sha == CA_PIN, 'CA timeline changed')
    elif mode == 'france64':
        check(sha == FR_PIN, 'French archive changed')
        check(len(records) == 64 and all(all(a['dt'] > 72 for a in r['history']) for r in records),
              'Unexpected close reference')
        records = [dict(group=r['group'],site=r['site'],stamp=r['timestamp'],file=r['file'],
                       digest=r['sha256'],size=[r['width'],r['height']],target=True) for r in records]
    else:
        check(mode=='france50' and sha == FR50_PIN and sum(r['target'] for r in records)==50,
              'French dated archive changed')
        check(all(Path(r['file']).name.startswith(r['group']+'T')
                  and r['group'].startswith(r['site']+'-') for r in records),
              'French camera or orientation changed')
    # Retain no answer fields when forming model inputs.
    clean = [{k:v for k,v in row.items() if k in ('digest','group','site','stamp','file','size','t','target')}
             for row in records]
    return sha, select(clean, mode)


def replay(output, root, inputs, mode, workers):
    check(1 <= workers <= 5, 'Only 1–5 three-thread CPU processes')
    output.mkdir(exist_ok=True)
    model = output/'smokeynet.onnx'
    pin, pairs = evaluate_inputs(inputs, mode)
    spec = dict(model=PIN, cutoff=THRESHOLD, nominal=60, exploratory=[48,72],
                input_digest=pin, mode=mode, targets=len(pairs))
    save(output/(mode+'.plan.json'),spec,True)
    store = output/'predictions'
    store.mkdir(exist_ok=True)
    todo = []
    results = []
    for row, prev in pairs:
        dt = row['stamp']-prev['stamp'] if prev else None
        meta = dict(group=row['group'], stamp=row['stamp'], key=row['digest'], site=row['site'],
                    previous=prev['digest'] if prev else None, dt=dt,
                    timing='missing' if prev is None else 'exact' if dt==60 else 'approximate')
        if prev is None:
            results.append(dict(meta,response=None,regions=[],best=None,peak=None))
            continue
        key = fingerprint([meta, PIN, THRESHOLD])
        path = store/(key+'.json')
        if path.exists():
            saved = json.loads(path.read_bytes())
            check(saved['hash']==fingerprint([key,saved['output']]),'Checkpoint mismatch')
            results.append(dict(meta,**saved['output']))
        else:
            todo.append(((root.resolve(),row,prev),meta,path,key))
    print('mode',mode,'targets',len(pairs),'pending',len(todo),flush=True)
    if todo:
        with ProcessPoolExecutor(max_workers=workers,initializer=init,initargs=(model,)) as pool:
            for (task, meta, path, key), result in zip(todo, pool.map(infer,[t[0] for t in todo]), strict=True):
                save(path,dict(hash=fingerprint([key,result]),output=result),True)
                results.append(dict(meta,**result))
                save(output/(mode+'.status.json'),dict(done=len(results),total=len(pairs)))
    results.sort(key=lambda r:(r['group'],r['stamp']))
    sealed = dict(plan=spec,outputs=results,checksum=fingerprint(results))
    save(output/(mode+'.forecast.json'),sealed,True)
    print('frozen',mode,Counter(row['timing'] for row in results),flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('root', type=Path)
    parser.add_argument('inputs', type=Path)
    parser.add_argument('mode', choices=['first','window','france64','france50'])
    parser.add_argument('--workers',type=int,default=1)
    args=parser.parse_args()
    replay(**vars(args))
