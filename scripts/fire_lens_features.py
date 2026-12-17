"""Build bounded same-camera histories and pre-suppression region features."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import torch
from torch.nn.functional import grid_sample

from scripts import fire_lens_detect as detect, fire_rise_inputs as history, fire_lens_cases as cases
from scripts.fire_onset import fingerprint, lock, read, require, serialize
from scripts.fire_plume_inputs import file_sha, partition

HEADS = ('primary', 'secondary', 'enhanced')
COUNT = 256
SIDE = 16
SEALED = {
    'replay': ('1f7246c3ba4b0b2388ae812f9f39a99230312cd72a51f755003e1b0a0afa08a1',
               '52146c5751c3d9a774c181dae8808cea9bd58a83bc9321fa1c78cce14a575da4'),
    'dev': ('4a97e0c8fa5cf733c1fed4e8cd32f8f7e5ebfaeef6a443ccaac924d30967f5a1',
            'c19d55d113836730b1c05c309ff043a7717444aafcfbbfc833595b659a2cf5df'),
}


def overlap(a,b):
    """Pairwise IoU of normalized corner boxes."""
    widths = (np.minimum(a[:,None,2:4],b[None,:,2:4])
              - np.maximum(a[:,None,:2],b[None,:,:2])).clip(0)
    acc = widths[:,:,0]*widths[:,:,1]
    def area(u):
        return (u[:,2]-u[:,0])*(u[:,3]-u[:,1])
    return acc/(area(a)[:,None]+area(b)[None,:]-acc).clip(1.e-12)


def opened(folder):
    inv, pred = SEALED[folder.name]
    collection = read(folder/'inventory.json', inv)
    require(collection['code']==file_sha(Path(cases.__file__)), 'Changed sampling')
    rows = read(folder/'inputs.json',collection['files']['inputs'])
    results = read(folder/'predictions.json',pred)
    plan = results['plan']
    require(plan['inputs']==collection['files']['inputs'] and plan['code']==file_sha(Path(detect.__file__)),
            'Detector recipe mismatch')
    protocol = fingerprint(serialize(plan))
    for row, rec in zip(rows,results['outputs'],strict=True):
        require(row['key']==rec['key'] and rec['plan']==protocol,'Different image')
    return list(zip(rows,results['outputs'],strict=True))


def dense(folder,row,record):
    path = folder/'raw'/(row['key']+'.npz')
    require(file_sha(path)==record['sha'],'Detector output changed')
    with np.load(path,allow_pickle=False) as raw:
        keys = detect.MODES if row['status']=='ok' else detect.MODES[:3]
        require(tuple(raw.files)==keys,'Wrong detector branches')
        return {k:raw[k] for k in keys}


def regions(outputs):
    ranked=[a[np.argsort(-a[:,4],kind='stable')[:COUNT]] for a in (outputs[k] for k in HEADS)]
    coords = np.vstack(ranked)
    require(all(len(x)==COUNT for x in ranked) and np.isfinite(coords).all(), 'Short or nonfinite detector output')
    shape = (coords[:,2:4]-coords[:,:2]).clip(1.e-6)
    logit = np.log(coords[:,4].clip(1.e-7))
    attrs = [np.log(shape[:,0]),np.log(shape[:,1]),logit,np.log1p(np.arange(len(coords)) % COUNT)]
    for i, pro in enumerate(ranked):
        affinity = overlap(coords,pro)
        score = pro[:,4]
        attrs.extend([(np.arange(len(coords))//COUNT==i), np.max(affinity,axis=1),
                      np.log(np.max(score[None,:]*affinity**2,axis=1).clip(1.e-7))])
    return coords,np.column_stack(attrs).astype(np.float32)


def tiles(image,coords):
    """Trace each proposed region at twice its extent without using its label."""
    scale = ((np.arange(SIDE,dtype=np.float32)+.5)/SIDE-.5)*2
    delta = np.stack(np.meshgrid(scale,scale),axis=-1)
    center = (coords[:,:2]+coords[:,2:4])*.5
    size = coords[:,2:4]-coords[:,:2]
    grid = (center[:,None,None,:]+delta[None]*size[:,None,None,:])*2-1
    source = torch.from_numpy(image).permute(2,0,1)[None].float()
    crop = grid_sample(source,torch.from_numpy(grid.reshape(1,-1,SIDE,2)),padding_mode='border',
                       align_corners=False)
    return crop.reshape(image.shape[-1],len(coords),SIDE,SIDE).transpose(0,1).round().byte().numpy()


def context(src, seq, k, metadata):
    indices = history.history(seq,k)
    require([seq[j]['digest'] for j in indices]==metadata['refs'],'History mismatch')
    if not indices:
        require(metadata['status']=='history','Insufficient history')
        return None
    merged = history.foreground(history.decode(src,seq[k]),[history.decode(src,seq[j]) for j in indices])
    if merged is None:
        require(metadata['status']=='unstable','Registration changed')
        return None
    encoded = cv2.imencode('.png',np.sort(merged[:,:,3:6],axis=2)[:,:,1])[1]
    require(fingerprint(encoded.tobytes())==metadata['change'],'Current and reference alignment changed')
    return merged


def observations(root, parts):
    seen = {}
    for part in parts:
        src, frames = history.source(root,part)
        for seq in partition([history.blind(f) for f in frames]):
            for i,row in enumerate(seq):
                key = row['digest']
                require(key not in seen, 'Duplicate input')
                seen[key] = (src, seq, i)
    return seen


def features(root, folder, workers):
    dest = folder/'crops'
    dest.mkdir(mode=0o700,exist_ok=True)
    rows = opened(folder)
    dev = folder.name=='dev'
    seen = observations(root, ('train','valid') if dev else ('timeline','fresh','extra'))
    recipe = dict(pins=list(SEALED[folder.name]),code=file_sha(Path(__file__)),geometry=file_sha(Path(history.__file__)))
    lock(dest/'plan.json',recipe)
    cv2.setNumThreads(1)
    torch.set_num_threads(1)

    def one(item):
        row, rec = item
        key = row['key']
        frame = context(*seen[key],row)
        if frame is None:
            return dict(key=key,sha=None)
        coords, inputs = regions(dense(folder,row,rec))
        path = dest/(key+'.npz')
        tmp = path.with_suffix('.partial')
        with tmp.open('wb') as stream:
            np.savez(stream, boxes=coords, attrs=inputs, crops=tiles(frame,coords))
        stamp = file_sha(tmp)
        if path.exists():
            require(file_sha(path)==stamp,'Different region features')
            tmp.unlink()
        else:
            tmp.replace(path)
        return dict(key=key,sha=stamp)
    with ThreadPoolExecutor(workers) as pool:
        items=list(pool.map(one,rows))
    lock(dest/'index.json',dict(plan=recipe,entries=items))
    print(folder.name,len(items),sum(bool(x['sha']) for x in items),file_sha(dest/'index.json'))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('dest',type=Path)
    p.add_argument('--workers',type=int,default=6)
    o=p.parse_args()
    for name in ('dev','replay'):
        features(o.root,o.dest/name,o.workers)
