"""Offline spatial calibration only. Never change selection, time, alarm status or operator queue."""
import argparse
from collections import defaultdict
import math
import os
from pathlib import Path
from statistics import median

from scripts import fire_canopy_score as scoring
from scripts.fire_onset import read,require,fingerprint

net=scoring.net
policy=scoring.policy
CONTOURS='c8f48612325c8feadce9673ea7254c04daecd3579fcd09cd8ed76fa352c9d128'
FRANCE='d9e8a1555cc73fe37cdd5f610f4c0d23e3fa686c5e1b17696bea2439230d60a7'
METHODS=('fixed','weak','strict')
FOLDER='位置与范围'


def centered(b,t):
    return t[0]<=(b[0]+b[2])/2<=t[2] and t[1]<=(b[1]+b[3])/2<=t[3]


def dimensions(b):
    require(len(b)==4 and 0<=b[0]<b[2]<=1 and 0<=b[1]<b[3]<=1,'Invalid extent')
    return b[2]-b[0],b[3]-b[1]


def resize(b,scale):
    if b is None:
        return None
    w,h=dimensions(b)
    a,c=scale
    require(all(math.isfinite(s) and s>0 for s in scale),'Invalid scale')
    x,y=(b[0]+b[2])/2,(b[1]+b[3])/2
    return [max(0,x-a*w/2),max(0,y-c*h/2),min(1,x+a*w/2),min(1,y+c*h/2)]


def fit(samples):
    # One vote per training day, regardless of its number of views or images.
    groups=defaultdict(list)
    for day,b,t in samples:
        if centered(b,t):
            groups[day].append([p/q for p,q in zip(dimensions(t),dimensions(b),strict=True)])
    require(bool(groups),'No usable development days')
    ratios=[[median(axis) for axis in zip(*rows,strict=True)] for rows in groups.values()]
    return dict(scale=[median(axis) for axis in zip(*ratios,strict=True)],days=len(groups),
                frames=sum(map(len,groups.values())))


def code():
    return {p.name:fingerprint(p.read_bytes()) for p in (Path(__file__),Path(scoring.__file__),
                                                        Path(policy.__file__),Path(net.__file__))}


def calibrate(root):
    scoring.settings(root)
    policy.disjoint(root)
    source=policy.load(root,'raccoon','train',policy.PINS['train'])
    tags={t['digest']:t for t in net.clips.maps.manifest(root,'train',True)}
    samples=[]
    for row in source:
        t=tags[row['digest']]
        if t['t']>=0 and t.get('box') and row['boxes'] and row['boxes'][0][0]>=.05:
            samples.append((t['event'],row['boxes'][0][1],t['box']))
    params=fit(samples)
    plan=dict(model=net.MODELS['raccoon'],code=code(),fit=params,calibration=scoring.CALIBRATION,
              train=policy.PINS['train'],validation=policy.PINS['valid'],events=scoring.PINS['raccoon'],
              contours=CONTOURS,france=FRANCE,reference=scoring.archive.FRAMES,methods=METHODS)
    print(params)
    return net.clips.maps.seal(root/net.HOME/FOLDER/'fit.json',plan)


def bounds(points,size):
    w,h=size
    require(len(points)>=3 and all(0<=x<w and 0<=y<h for x,y in points),'Outside original frame')
    x,y=zip(*points,strict=True)
    box=[min(x)/w,min(y)/h,max(x)/w,max(y)/h]
    dimensions(box)
    return box


def tally(cases,scale):
    n=issued=before=after=lost=added=0
    for box,refs in cases:
        n+=1
        if not box:
            continue
        issued+=1
        old=any(net.overlap(box,t)>=.5 for t in refs)
        new=any(net.overlap(resize(box,scale),t)>=.5 for t in refs)
        before+=old
        after+=new
        lost+=int(old and not new)
        added+=int(new and not old)
    return dict(total=n,issued=issued,before=before,after=after,lost=lost,added=added)


def geometry(root,frames,rows,predictions,scale):
    contours=read(root/'样本库/labels/contours.json',CONTOURS)
    cases=[]
    for s,r in zip(frames,rows,strict=True):
        require(s['digest']==r['key'],'Image mismatch')
        if not r['truth'] or s['file'] not in contours:
            continue
        core=bounds(contours[s['file']],s['size'])
        cases.append(dict(key=r['key'],t=r['t'],contour=core,reference=r['truth'],
                         iou=max(net.overlap(core,t) for t in r['truth'])))
    def batch(data):
        return dict(frames=len(data),below=sum(t['iou']<.5 for t in data),median=median(t['iou'] for t in data),
                    annotations={k:tally(((predictions[x['key']],[x[k]] if k=='contour' else x[k]) for x in data),
                                         scale) for k in ('contour','reference')})
    return dict(all=batch(cases),early=batch([x for x in cases if 0<=x['t']<=60]),frames=cases)


def france_frames(root,scale):
    from scripts import fire_canopy_france as labels
    directory=root/net.HOME/labels.photos.FOLDER
    meta=read(directory/'index.json',FRANCE)
    truth={key:regions for key,_,regions in labels.references(root) if regions}
    regions={}
    for i,pin in enumerate(meta['blocks']):
        for s in read(directory/f'{i:04d}.json',pin)['rows']:
            if s['key'] in truth:
                require(s['key'] not in regions,'Duplicate image')
                regions[s['key']]=labels.predictions(s)
    require(regions.keys()==truth.keys(),'Incomplete transfer test')
    return {k:tally(((v[k],truth[key]) for key,v in regions.items()),scale) for k in ('raccoon','raccoon_weak')}


def validate(root,scale):
    frames=policy.load(root,'raccoon','valid',policy.PINS['valid'])
    tags={t['digest']:t for t in net.clips.maps.manifest(root,'valid',True)}
    samples=[]
    for row in frames:
        tag=tags[row['digest']]
        if tag['t']>=0 and tag.get('box'):
            p,b=row['boxes'][0] if row['boxes'] else (0,None)
            samples.append((b if p>=.05 else None,[tag['box']]))
    return tally(samples,scale)


def compare(root,pin):
    dest=root/net.HOME/FOLDER
    require(pin and len(pin)==64,'Need the fixed scale protocol')
    trial=read(dest/'fit.json',pin)
    require(code()==trial['code'],'Changed evaluation')
    scale=trial['fit']['scale']
    cut=scoring.settings(root)
    images=[s for part in net.EVENTS for s in policy.load(root,'raccoon',part,trial['events'][part])]
    rows,_=scoring.archive.join(root)
    values=policy.stream(images)
    reports={}
    for name in METHODS:
        original={k:policy.decisions(s,cut)[name] for k,s in values.items()}
        fitted={k:resize(v,scale) for k,v in original.items()}
        require(all(bool(original[k])==bool(v) for k,v in fitted.items()),'Changed signal')
        metrics=scoring.compare(rows,dict(original=original,fitted=fitted))
        old,new=metrics['original'],metrics['fitted']
        require(all(old[k]==new[k] for k in ('frames','prior','prior_groups','missing')),'Changed burden')
        active={k:v for k,v in metrics.items() if k in ('original','fitted')}
        print(name,[(len(x['early']),x['strict'],len(x['first']),x['correct'],x['prior']) for x in (old,new)])
        reports[name]=active
        if name=='weak':
            shape=geometry(root,images,rows,original,scale)
    valid=validate(root,scale)
    french=france_frames(root,scale)
    print('valid',valid,'transfer',french)
    print('contours',shape['early'])
    return net.clips.maps.seal(dest/'report.json',dict(protocol=pin,results=reports,validation=valid,
                                                      transfer=french,geometry=shape))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('mode',choices=('fit','score'))
    parser.add_argument('pin',nargs='?')
    args=parser.parse_args()
    os.umask(0o077)
    root_path=args.root.resolve()
    print(calibrate(root_path) if args.mode=='fit' else compare(root_path,args.pin))
