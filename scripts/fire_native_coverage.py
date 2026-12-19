"""Offline ablation. Never use a best-overlap box as a prediction."""
import argparse
from io import BytesIO
import json
from pathlib import Path

import numpy as np

from scripts.fire_bench import checksum
from scripts.fire_codec_train import earliest
from scripts.fire_feature_maps import checked,seal
from scripts.fire_native_frames import SPLITS,blocks
from scripts.fire_native_views import INPUT,FRACTION,verify,views
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import (
    COUNT,PRIMARY,SECONDARY,BASE,datasets,source,observe,read,
)
from scripts.fire_ridge_views import intersection

ORIGINAL = '752ef1ef4985362600247556a53a027b7f38764fff5a67dfb49e448002ee3a9c'
# Each includes the ordered input list, exact frame and detector digests.
PINS = dict(valid='e448a1817979161c67d7e4b9280de565888e7d3d80bab9ddcd20c662b91fa675',
    timeline='23fd77489a6ce3c2bdcd72d73b3d776905f588f040461d1170f957d92df6bd7e',
    days='7d8e9f0419efeec04487a49642e14558c5be3c045f8159ebc6735afba83d05b7')


def pairs(dest,bank,name,rows):
    root = dest/'views'
    header = json.loads(checked(root/name/'index.json',PINS[name]))
    config = json.loads(checked(root/'policy.json',header['policy']))
    require(config['weights']==[PRIMARY,SECONDARY] and config['input']==INPUT and config['fraction']==FRACTION)
    require(config['script']==checksum(Path(__file__).with_name('fire_native_views.py').read_bytes()))
    require(config['detector']==checksum(Path(observe.__code__.co_filename).read_bytes()))
    proofs = json.loads(checked(dest/'raw'/name/'index.json',header['proof']))
    index = json.loads(checked(bank/'index.json',ORIGINAL))
    original = read(bank,name,rows,index[name])
    offset = 0
    for file,batch in blocks(rows):
        card = json.loads(checked(root/name/file,header['blocks'][file]))
        wanted = verify(card,name,header['policy'],proofs[file],[v['watch'] for v in batch])
        data = np.load(BytesIO(checked((root/name/file).with_suffix('.npy'),card['data'])),allow_pickle=False)
        require(data.shape==wanted and np.isfinite(data).all())
        for matrix in data:
            sets = dict(watch=original[offset:offset+1])
            start = 0
            for label in views(name):
                end = start + (4 if label.endswith('_tiles') else 1)
                sets[label] = matrix[start:end]
                start = end
            yield sets
            offset += 1
    require(offset==len(rows))


def candidates(boxes,score):
    sizes = boxes[:,2:4]-boxes[:,:2]
    return boxes[(sizes.min(axis=1)>=.002)&(sizes.prod(axis=1)<.15)&(boxes[:,4]>=score)]


def select(bank):
    # No truth or temporal offset. At most one proposed review position per rule.
    a,b = (candidates(bank[:,i].reshape(-1,5),limit) for i,limit in enumerate((.2,.05)))
    all_boxes = np.concatenate([a,b])
    peak = all_boxes[all_boxes[:,4].argmax()] if len(all_boxes) else None
    position = None
    if len(a) and len(b):
        both = intersection(a,b)>=.25
        if both.any():
            joint = (a[:,4,None]*b[None,:,4])*both
            i,j = np.unravel_index(joint.argmax(),joint.shape)
            position = (a[i] if a[i,4]>=b[j,4] else b[j])[:4].tolist()
    return dict(strong=peak[:4].tolist() if peak is not None and peak[4]>=.50 else None,
                paired=position)


def geometry(bank,truth):
    # All eligible coordinates regardless of confidence. Equal budget keeps 512 per detector.
    def possible(raw):
        b = raw.reshape(-1,5)
        scores = intersection(b,np.asarray([truth],dtype=np.float64))[:,0]
        return bool((scores>=.5).any())
    return dict(full=possible(bank),equal=possible(bank[:,:,:COUNT//len(bank)]))


def forecast(root,encoded,bank,dest):
    data = {}
    for group,(_,rows) in datasets(root,encoded).items():
        if group not in SPLITS:
            continue
        data[group] = [
            dict(watch=rec['watch'],choices={k:select(v) for k,v in frame.items()})
            for rec,frame in zip(rows,pairs(dest,bank,group,rows),strict=True)]
    return seal(dest/'chosen.json',dict(rows=data,pins=PINS,model=ORIGINAL,
                script=checksum(Path(__file__).read_bytes())))


def covered(rect,box):
    return bool(rect and intersection(np.array([rect]),np.array([box]))[0,0]>=.5)


def burden(rows):
    last = {}
    runs = 0
    for r in sorted(rows,key=lambda v:v['stamp']):
        key = r['group']
        if key not in last or r['stamp']-last[key]>300:
            runs += 1
        last[key] = r['stamp']
    return dict(added=len(rows),novel=sum(not v['weak'] for v in rows),runs=runs)


def summarize(examples,inputs):
    stats = dict(frames=len(examples),groups=len({r['group'] for r in examples}))
    output = {}
    for mode in inputs:
        counts = {key:sum(r['possible'][mode][key] for r in examples) for key in ('equal','full')}
        for rule in ('strong','paired'):
            found = [r for r in examples if r['available'] and r['choices'][mode][rule]]
            hits = [r for r in found if covered(r['choices'][mode][rule],r['box'])]
            counts[rule] = {**burden(found), 'matched':len(hits),'groups':len({r['group'] for r in hits})}
        output[mode] = counts
    return dict(**stats,views=output)


def report(root,encoded,bank,dest,pin):
    data = json.loads(checked(dest/'chosen.json',pin))
    require(data['pins']==PINS and data['model']==ORIGINAL and data['script']==checksum(Path(__file__).read_bytes()))
    truth = source(root)
    stored = json.loads(checked(encoded/'baseline.json',BASE))
    annotated,background,days = [],[],[]
    result = dict(predictions=pin)
    for name,(_,rows) in datasets(root,encoded).items():
        if name not in SPLITS:
            continue
        labels = truth.get(name,[None]*len(rows))
        base = stored['scores'].get(name,[None]*len(rows))
        onset = earliest(labels) if name!='days' else {}
        for frame,row,pred,label,current in zip(pairs(dest,bank,name,rows),rows,
                data['rows'][name],labels,base,strict=True):
            require(row['watch']==pred['watch'] and (current is None or row['watch']==current['watch']))
            free = current is None or (current['good'] and not any(current[k] for k in ('cue','alarm','follow')))
            record = dict(group=row['group'],stamp=row['stamp'],available=free,
                          weak=bool(current and current['weak']),**pred)
            if label:
                require(label['digest']==row['digest'] and label['stamp']==row['stamp'])
                if label['box'] and label.get('box_status','annotated')=='annotated':
                    coverage = {k:geometry(v,label['box']) for k,v in frame.items()}
                    annotated.append(dict(record,box=label['box'],t=label['t'],possible=coverage))
                elif name=='timeline' and label['box_status']=='pre_onset' and row['stamp']<=onset[label['event']]-300:
                    background.append(record)
            else:
                days.append(record)
        if name=='valid':
            result['valid'] = summarize(annotated,frame.keys())
            annotated = []
    require(len(annotated)==226 and len(background)==638 and len(days)==2880)
    for label,group in [('all',annotated),('early',[r for r in annotated if 0<=r['t']<60]),
                        ('minute',[r for r in annotated if 0<=r['t']<=60])]:
        result[label] = summarize(group,group[0]['choices'])
    for label,group in [('prior',background),('days',days)]:
        result[label] = {key:{rule:burden([r for r in group if r['available'] and r['choices'][key][rule]])
                        for rule in ('strong','paired')} for key in group[0]['choices']}
    return seal(dest/'coverage.json',result)


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ('root','encoded','bank','dest'):
        ap.add_argument(name,type=Path)
    args = ap.parse_args()
    params = (args.root,args.encoded,args.bank,args.dest)
    locked = forecast(*params)
    print('sealed',locked,flush=True)
    print('report',report(*params,locked))
