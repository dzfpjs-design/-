"""Offline CPU replay of all proposals on the same gateway images as the top-only study."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

import numpy as np

from generic_agents import smoke_detector as detector
from generic_agents.fire_compute import load_detector
from generic_agents.smoke_sequence import _box, _unit
from scripts import fire_continuity_controls as controls, fire_position_comparison as pc
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou


parts = pc.batch.run
WEIGHTS = parts.trial.MODELS
MINIMUM = .05
COUNTS = dict(archive=462, vn=72, stress=80, timeline=360)


class Capture:
    """Keep the output of the deployed preprocessing and peak selector, without a second call."""

    def __init__(self, engine):
        self.engine = engine
        self.raw = None

    def run(self, outputs, inputs):
        require(self.raw is None, 'Unexpected repeated inference')
        values = self.engine.run(outputs, inputs)
        self.raw = values[0]
        return values


def extract(head, image, bounds, size):
    capture = Capture(head.model)
    proxy = SimpleNamespace(model=capture, name=head.name, size=head.size)
    peak, first = detector._Detector.__call__(proxy, image)
    raw = capture.raw[0]
    require(np.isfinite(raw).all(), 'Non-finite detector output')
    h, w = image.shape[:2]
    scale = head.size/max(h,w)
    rw, rh = round(w*scale), round(h*scale)
    left, top = (head.size-rw)//2, (head.size-rh)//2
    primary = parts.controls.project(bounds, size, first)
    kept, valid = [], 0
    ids = np.flatnonzero(raw[4]>=MINIMUM)
    for idx in ids[np.argsort(-raw[4,ids], kind='stable')]:
        x,y,width,height,s = map(float, raw[:,idx])
        box = detector._box(tuple(min(1.,max(0.,v)) for v in (
                (x-width/2-left)/rw, (y-height/2-top)/rh,
                (x+width/2-left)/rw, (y+height/2-top)/rh)))
        if box is None or s < MINIMUM:
            continue
        box = parts.controls.project(bounds, size, box)
        valid += 1
        if len(kept) < 32 and not any(iou(v['box'],box)>=.45 for v in kept):
            kept.append(dict(score=s,box=box))
    if primary and peak>=MINIMUM:
        require(kept and kept[0] == dict(score=peak,box=primary), 'Top location changed')
    return dict(peak=[peak,primary], proposals=kept, valid=valid)


def initialize(root):
    global networks
    pair = load_detector('cpu')
    require((pair.primary.digest,pair.secondary.digest) == WEIGHTS[:2], 'Changed weights')
    networks = (pair.primary,pair.secondary,parts.bench.Candidate(root/'盲测/pyronear11.onnx'))


def validate(row, meta, spec):
    require(row['input']==meta and row['spec']==spec and len(row['views'])==5
            and type(row['ms']) in (int,float) and 0<row['ms']<float('inf'), 'Wrong replay')
    w,h = meta['size']
    for outputs, (x,y,r,b) in zip(row['views'],parts.windows((w,h)),strict=True):
        require(len(outputs)==3, 'Missing head')
        def inside(box):
            return _box(box) and x/w <= box[0] < box[2] <= r/w and y/h <= box[1] < box[3] <= b/h
        for head in outputs:
            peak, first = head['peak']
            items = head['proposals']
            require(_unit(peak) and (first is None or inside(first)) and len(items)<=32
                    and type(head['valid']) is int and head['valid']>=len(items)
                    and bool(head['valid']) == bool(items), 'Invalid detector result')
            if first and peak >= MINIMUM:
                require(items and items[0]==dict(score=peak,box=first), 'Peak disagrees with proposals')
            bound = peak
            for n,p in enumerate(items):
                require(_unit(p['score']) and MINIMUM<=p['score']<=bound and inside(p['box'])
                        and all(iou(q['box'],p['box'])<.45 for q in items[:n]), 'Bad candidate')
                bound = p['score']


def infer(task):
    out, spec, meta, files = task
    file = out/'rows'/(meta['images'][0]+'.json')
    if not file.exists():
        start = perf_counter()
        views = []
        for path, sha, bounds in zip(files,meta['images'],parts.windows(meta['size']),strict=True):
            image = detector._decode(checked(path,sha))
            views.append([extract(net,image,bounds,meta['size']) for net in networks])
        result = dict(input=meta,spec=spec,views=views,ms=round((perf_counter()-start)*1000,3))
        validate(result,meta,spec)
        controls.checkpoint(file,result)
    raw = controls.checkpoint(file)
    validate(json.loads(raw),meta,spec)
    return meta['images'][0],digest(raw)


def collection(root, previous, part):
    """Image identity is the gateway JPEG hash. All five source digests must agree."""
    if part=='timeline':
        folder=previous/'timeline'
        pin=controls.ORIGINAL
        ledger=pc.read(folder/'index.json',pin)
        for meta,_,_ in controls.ordered(root,folder,pin):
            name=meta['group']
            record=folder/name/f"{meta['frame']:03d}.json"
            images=json.loads(checked(record,ledger['files'][meta['id']]))['input']['images']
            yield meta['id'],dict(size=list(controls.NATIVE),images=images),None
        return
    folder = root/pc.batch.HOME/part
    index = pc.read(folder/'scores.json',pc.REFERENCE[part])
    if part=='stress':
        for g in pc.bg.read(folder,index['inputs']):
            for row in g['rows']:
                files = [folder/row['id']/name for name in ('full.jpg','0.jpg','1.jpg','2.jpg','3.jpg')]
                yield row['id'],dict(size=row['size'],images=row['images']),files
    else:
        for item in pc.batch.inputs(root,part,index['input']):
            row = item['row']
            files = [folder/row['sha256']/f'{i}.jpg' for i in range(5)]
            yield row['id'],dict(size=[row['width'],row['height']],images=item['images']),files


def snapshot():
    import cv2
    import onnxruntime as ort
    return dict(procedure=digest(Path(__file__).read_bytes()), models=list(WEIGHTS), provider='cpu',
                ort=ort.__version__, numpy=np.__version__, cv=cv2.__version__, sources=pc.REFERENCE,
                upstream={m.__name__:digest(Path(m.__file__).read_bytes()) for m in
                          (detector,controls,parts.controls,parts.bench)}, timeline=controls.ORIGINAL)


def prepare(root, previous):
    samples, joins = {}, {}
    for part, total in COUNTS.items():
        group = joins[part] = {}
        for key,meta,paths in collection(root,previous,part):
            source = meta['images'][0]
            require(key not in group and len(meta['images'])==5 and source not in group.values(),
                    'Repeated photo within cohort')
            group[key] = source
            if source in samples:
                require(part=='timeline' and source in joins['stress'].values()
                        and samples[source][0]==meta, 'Different input for shared JPEG')
            else:
                samples[source] = meta, paths
        require(len(group)==total, 'Wrong cohort size')
    require(len(samples)==sum(COUNTS.values())-8, 'Expected eight common probes')
    return joins,samples


def run(root, previous, out, workers):
    require(1<=workers<=8, 'Use 1 to 8 CPU workers')
    spec=seal(out/'spec.json',snapshot())
    joins, samples = prepare(root,previous)
    results={}
    with ProcessPoolExecutor(workers, mp_context=mp.get_context('spawn'), initializer=initialize,
                             initargs=(root,)) as pool:
        def batch(tasks):
            for key,checksum in pool.map(infer,tasks):
                require(key not in results, 'Repeated inference')
                results[key] = checksum
                if len(results)%20==0:
                    print('verified',len(results),flush=True)
        batch((out,spec,meta,files) for meta,files in samples.values() if files)
        records,videos,groups=controls.panel(root,False)
        for name,(_,path,frames,_) in zip(videos,records,strict=True):
            if name not in groups:
                continue
            keys = [m['watch'] for m in frames if m['watch'] not in results]
            with TemporaryDirectory(dir=out) as temp:
                if any(not (out/'rows'/(k+'.json')).exists() for k in keys):
                    payload = [name,str(path/'video.mp4'),parts.windows(controls.NATIVE),
                               [x['pts'] for x in frames],videos,groups[name]]
                    subprocess.run([sys.executable,'-B','-m','scripts.fire_continuity_controls',
                                    'decode',str(root),temp],input=json.dumps(payload).encode(),
                                   check=True,timeout=240)
                batch((out,spec,samples[m['watch']][0],[Path(temp)/f"{m['i']}-{v}.jpg" for v in range(5)])
                      for m in frames if m['watch'] in keys)
    require(results.keys()==samples.keys(), 'Partial replay')
    return seal(out/'index.json',dict(spec=spec,joins=joins,files=results))


def read(root, previous, out, pin):
    index = pc.read(out/'index.json',pin)
    require(pc.read(out/'spec.json',index['spec'])==snapshot(), 'Different detector protocol')
    joins, samples=prepare(root,previous)
    require(index['joins']==joins and index['files'].keys()==samples.keys(), 'Wrong manifest')
    results={}
    for key, (meta,_) in samples.items():
        path = out/'rows'/(key+'.json')
        raw = controls.checkpoint(path)
        require(digest(raw)==index['files'][key], 'Changed detector results')
        row = json.loads(raw)
        validate(row,meta,index['spec'])
        results[key]=row
    return joins, results


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('previous',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('--workers',type=int,default=4)
    args=parser.parse_args()
    print(run(args.root,args.previous,args.out,args.workers),flush=True)
