"""Offline comparison of native whole-image inference and overlapping square views."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import math
import os
from pathlib import Path
from time import perf_counter

import numpy as np

from scripts import fire_canopy as engine
from scripts.fire_onset import fingerprint, read, require, serialize

CASE = '待核原片-1218'
STUDY = '原片视野对比'
CASE_PIN = '63bc7d8c69fb88843dd9ea37ae4a5cf9fa73b2b12171f4d6741918a4546b5e87'
EDGE = 1024
STRIDE = 768
MODEL = 'raccoon'


def origins(length):
    require(length >= EDGE, 'Image is smaller than the study window')
    n = math.ceil((length - EDGE) / STRIDE)
    if not n:
        return [0]
    return [round(i*(length-EDGE)/n) for i in range(n+1)]


def cases(root):
    # Exact same case and time order as the earlier full-frame run.
    folder = root / CASE
    plan = read(folder / 'plan.json', CASE_PIN)
    rows = read(folder / 'c3-inputs.json', plan['inputs'])
    return [dict(file=CASE+'/'+item['file'], size=[3072, 2048], digest=item['sha256'])
            for item in rows]


def historical(root):
    from scripts.fire_auxiliary_score import join
    events, days = join(root)
    sizes = {}
    for part in {row['part'] for row in events + days}:
        _, archive = engine.clips.dataset(root, part)
        sizes.update({row['digest']:row['size'] for row in archive})
    early = [row for row in events if 0 <= row['t'] <= 60 and row['truth']]
    before = {}
    for row in events:
        if row['kind'] == 'pre_onset':
            old = before.get(row['group'])
            if not old or old['stamp'] < row['stamp']:
                before[row['group']] = row
    # Fixed times independent of scores, one midpoint per 16th of a camera record.
    selected = []
    for group in sorted({d['group'] for d in days}):
        segment = sorted((d for d in days if d['group'] == group), key=lambda d:d['stamp'])
        selected.extend(segment[len(segment)*(2*i+1)//32] for i in range(16))
    require((len(early), len(before), len(selected)) == (49, 52, 144), 'Different coverage')
    return [dict(file=s['file'], digest=s['key'], size=sizes[s['key']])
            for s in early + list(before.values()) + selected]


def inputs(root):
    rows = cases(root) + historical(root)
    require(len(rows) == len({s['digest'] for s in rows}) == 335, 'Duplicate or missing frame')
    return rows


def unproject(raw, window, image):
    """Map the unpadded output canvas back to the sensor raster before NMS."""
    left, top, width, height = window
    w, h = image
    count = sum((width//stride)*(height//stride) for stride in (8, 16, 32))
    require(raw.shape == (1,5,count) and np.isfinite(raw).all()
            and 0 <= raw[0,4].min() and raw[0,4].max() <= 1, 'Invalid output raster')
    candidates = np.flatnonzero(raw[0,4] >= .001)
    candidates = candidates[np.argsort(-raw[0,4,candidates], kind='stable')]
    chosen = []
    for x,y,bw,bh,prob in raw[0].T[candidates].tolist():
        x0, y0 = max(0,x-bw/2), max(0,y-bh/2)
        x1, y1 = min(w-left,width,x+bw/2), min(h-top,height,y+bh/2)
        if x1 <= x0 or y1 <= y0:
            continue
        box = [(left+x0)/w, (top+y0)/h, (left+x1)/w, (top+y1)/h]
        if all(engine.overlap(box, old) <= .5 for _,old in chosen):
            chosen.append([prob,box])
        if len(chosen) == 8:
            break
    return chosen


def scan(model, image, left, top, width, height):
    patch = image[top:top+height, left:left+width]
    require(patch.shape == (height,width,3), 'Invalid input size or crop')
    if width%32 or height%32:
        # Preserve sensor scale, pad only the right/bottom to complete the final stride.
        patch = np.pad(patch, ((0,-height%32), (0,-width%32), (0,0)), constant_values=114)
        height, width = patch.shape[:2]
    x = np.ascontiguousarray(patch[:,:,::-1].transpose(2,0,1)[None], dtype=np.float32)
    x /= 255.
    return unproject(model.run(None, {'images':x})[0], (left,top,width,height), image.shape[1::-1])


def combine(tiles):
    keep = []
    for item in sorted((v for t in tiles for v in t), key=lambda v:-v[0]):
        if all(engine.overlap(item[1], prev[1]) <= .5 for prev in keep):
            keep.append(item)
    return keep[:8]


def process(image, model):
    h, w = image.shape[:2]
    t0 = perf_counter()
    square = engine.detect(model, image)
    t1 = perf_counter()
    native = scan(model, image, 0, 0, w, h)
    t2 = perf_counter()
    views = [scan(model, image, x, y, EDGE, EDGE) for y in origins(h) for x in origins(w)]
    tiled = combine(views)
    t3 = perf_counter()
    return dict(square=square, native=native, tiles=views, tiled=tiled,
                ms=[round((b-a)*1000, 2) for a,b in ((t0,t1),(t1,t2),(t2,t3))])


def score(job):
    root, pin, item = job
    target = root/STUDY/'frames'/(item['digest']+'.json')
    if not target.exists():
        image = engine.images.image(root, item)
        model = engine.load(root/engine.HOME/'权重', MODEL)
        result = process(image, model)
        engine.clips.maps.seal(target, dict(plan=pin, key=item['digest'], **result))
    else:
        engine.clips.maps.checked(root/item['file'], item['digest'])
    raw = target.read_bytes()
    data = read(target, fingerprint(raw))
    w, h = item['size']
    require(data['plan'] == pin and data['key'] == item['digest']
            and len(data['tiles']) == len(origins(w))*len(origins(h))
            and data['tiled'] == combine(data['tiles']), 'Stale or incomplete result')
    for k, ms in zip(('square','native','tiled'),data['ms'],strict=True):
        engine.check([dict(key=data['key'], boxes=data[k], ms=ms)], [item])
    return fingerprint(raw)


def run(root, workers):
    rows = inputs(root)
    folder = root/STUDY
    pin = engine.clips.maps.seal(folder/'protocol.json', dict(
        files=[fingerprint(Path(x).read_bytes()) for x in (__file__, engine.__file__)],
        model=engine.MODELS[MODEL], sample=fingerprint(serialize(rows)), case=CASE_PIN,
        score=[.5,.2], metric='first and any IoU >= 0.50', control='independent frames only',
        engine=engine.ort.__version__, cv=engine.cv2.__version__, numpy=np.__version__))
    print('protocol', pin, flush=True)
    files = {}
    with ProcessPoolExecutor(workers) as pool:
        for item, digest in zip(rows, pool.map(score, [(root,pin,item) for item in rows]), strict=True):
            files[item['digest']] = digest
            if len(files) % 10 == 0:
                print(len(files), len(rows), flush=True)
    return engine.clips.maps.seal(folder/'results.json', dict(plan=pin, files=files))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('--workers', type=int, choices=range(1,25), default=12)
    args = parser.parse_args()
    os.umask(0o077)
    print(run(args.root.resolve(), args.workers))
