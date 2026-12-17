"""Offline dense output before any threshold or suppression. Never reads annotation data."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse

import cv2
import numpy as np

from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_onset import lock, read, require, fingerprint, serialize

MODES = ('primary','secondary','large','enhanced','large_enhanced')


def pack(img, edge, square):
    h, w = img.shape[:2]
    scale = edge / max(w, h)
    rw, rh = round(w*scale), round(h*scale)
    ph, pw = (edge, edge) if square else (((rh+31)//32)*32, ((rw+31)//32)*32)
    left, top = (pw-rw)//2, (ph-rh)//2
    canvas = np.full((ph,pw,3), 114, np.uint8)
    canvas[top:top+rh, left:left+rw] = cv2.resize(img,(rw,rh))
    batch = np.ascontiguousarray(canvas[:,:,::-1].transpose(2,0,1)[None],dtype=np.float32)
    batch /= 255
    return batch, (left,top,rw,rh)


def decode(values, transform):
    require(values.ndim == 3 and values.shape[:2] == (1,5) and values.shape[2]
            and np.isfinite(values).all() and np.min(values[0,4]) >= 0 and np.max(values[0,4]) <= 1,
            'Bad detector output')
    left,top,rw,rh = transform
    cx,cy,bw,bh,score = values[0]
    corners = np.stack(((cx-bw/2-left)/rw, (cy-bh/2-top)/rh,
                        (cx+bw/2-left)/rw, (cy+bh/2-top)/rh),axis=1).clip(0,1)
    valid = (corners[:,2] > corners[:,0]) & (corners[:,3] > corners[:,1])
    return np.column_stack([corners, score])[valid].astype(np.float32)


def enhance(image, change):
    """Increase local deviations only, without stretching absolute background brightness."""
    h, w = image.shape[:2]
    # The delta archive stores a signed difference at gain five and bias 128.
    dev = cv2.resize(change, (w,h)).astype(np.float32) - 128.
    effect = np.clip(dev*.4, -42, 42)[:, :, None]
    return np.uint8(np.clip(image.astype(np.float32) + effect, 0, 255))


def init():
    global pair
    from generic_agents.fire_compute import load_detector
    cv2.setNumThreads(1)
    pair = load_detector('cpu')
    require((pair.primary.digest,pair.secondary.digest)==(PRIMARY,SECONDARY), 'Weights changed')


def infer(img, det, edge, square):
    batch, geometry = pack(img, edge, square)
    raw = det.model.run(None, {det.name: batch})[0]
    return decode(raw, geometry)


def run(job):
    from generic_agents.smoke_detector import _decode
    root, folder, dest, entry, recipe = job
    key = entry['key']
    src = (root/entry['file']).resolve()
    require(src.is_relative_to(root), 'Unsafe image path')
    blob = src.read_bytes()
    require(fingerprint(blob) == key, 'Image changed')
    delta = None
    if entry['status'] == 'ok':
        delta = (folder/'delta'/(key+'.png')).read_bytes()
        require(fingerprint(delta)==entry['change'], 'History changed')
    target = dest/(key+'.npz')
    pointer = target.with_suffix('.json')
    if pointer.exists():
        record = read(pointer)
        require(record['key'] == key and record['plan'] == recipe
                and fingerprint(target.read_bytes()) == record['sha'], 'Invalid output checkpoint')
        return record
    img = _decode(blob)
    require(list(img.shape[1::-1]) == entry['size'], 'Size mismatch')
    values = dict(primary=infer(img,pair.primary,1280,True),
                  secondary=infer(img,pair.secondary,1024,True),
                  large=infer(img,pair.secondary,2048,False))
    if delta:
        change = cv2.imdecode(np.frombuffer(delta, np.uint8),cv2.IMREAD_GRAYSCALE)
        require(change is not None and change.shape==(1024,1536),'Bad residual')
        view = enhance(img, change)
        values.update(enhanced=infer(view,pair.primary,1280,True),
                      large_enhanced=infer(view,pair.secondary,2048,False))
    tmp = target.with_suffix('.partial')
    with tmp.open('wb') as f:
        np.savez(f, **values)
    tmp.replace(target)
    record = dict(key=key, plan=recipe, sha=fingerprint(target.read_bytes()))
    lock(pointer,record)
    return record


def predict(root, folder, input_sha, workers):
    import onnxruntime
    entries = read(folder/'inputs.json', input_sha)
    require(len(entries)==len({r['key'] for r in entries}) and
            all(set(r)=={'file','key','size','change','status','refs'} and
                len(r['key'])==64 and all(c in '0123456789abcdef' for c in r['key'])
                and r['status'] in ('ok','unstable','history')
                and (r['status']=='ok')==bool(r['change']) for r in entries), 'Invalid inputs')
    dest = folder/'raw'
    dest.mkdir(mode=0o700,exist_ok=True)
    plan = dict(inputs=input_sha, model=[PRIMARY,SECONDARY],runtime=onnxruntime.__version__,
                code=fingerprint(Path(__file__).read_bytes()),opencv=cv2.__version__,numpy=np.__version__)
    lock(dest/'plan.json',plan)
    recipe = fingerprint(serialize(plan))
    results = []
    with ProcessPoolExecutor(workers,initializer=init) as pool:
        for r in pool.map(run, ((root,folder,dest,e,recipe) for e in entries)):
            results.append(r)
            if len(results)%10 == 0:
                print(len(results), len(entries), flush=True)
    lock(folder/'predictions.json', dict(plan=plan, outputs=results))
    print(len(results),fingerprint((folder/'predictions.json').read_bytes()),flush=True)


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('folder',type=Path)
    p.add_argument('input_sha')
    p.add_argument('--workers',type=int,default=8)
    opt=p.parse_args()
    predict(opt.root.resolve(),opt.folder,opt.input_sha,opt.workers)
