"""Causal six-frame camera clips. No smoke scores, review marks or future pixels."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scripts import fire_plume_inputs as source, fire_feature_maps as maps
from scripts import fire_shift_lens as shift, fire_season_cache as season
from scripts.fire_onset import require

HOME = '连续帧烟羽'
W,H = source.W,source.H
N = 6
C = 2*N
PARTS = ('train','valid','learn','ridge',*maps.SOURCES,*shift.PARTS,'reserved')
BATCH = 40


def dataset(root,part):
    require(part in PARTS,'Unknown split')
    if part in maps.FILES:
        folder = root/maps.FILES[part][0]
        rows = maps.manifest(root,part)
        if part=='valid':
            rows = [r for r in rows if r['site'] in ('bl','mg')]
    elif part in shift.PARTS:
        folder,rows = shift.dataset(root,part)
    elif part in ('learn','ridge'):
        folder = root/'季节值守/固定机位'
        rows = season.read(folder,part)
    else:
        from scripts import fire_raw_day
        folder,rows = fire_raw_day.dataset(root)
    require(folder.resolve().is_relative_to(root),'Untrusted image root')
    source.partition(rows)
    return folder,[{k:r[k] for k in ('file','stamp','group','digest','size')} for r in rows]


def sequence(batch,i):
    if i<N-1:
        return []
    rows = batch[i+1-N:i+1]
    if (any(r['group']!=rows[0]['group'] or r['size']!=rows[0]['size'] for r in rows)
            or len(set(r['digest'] for r in rows))!=N
            or any(not 30<=b['stamp']-a['stamp']<=150 for a,b in zip(rows,rows[1:]))
            or rows[-1]['stamp']-rows[0]['stamp']>480):
        return []
    return list(range(i-N+1,i+1))


def encode(frames):
    """Preserve order of radiometric changes and local texture changes."""
    require(len(frames)==N,'Incomplete clip')
    current = frames[-1][1]
    grays = []
    for _,old in frames[:-1]:
        d = source.translate(old,current)
        if d is None:
            return None
        grays.append(cv2.warpAffine(old,np.float32([[1,0,d[0]],[0,1,d[1]]]),(W,H),
                     dst=current.copy(),borderMode=cv2.BORDER_TRANSPARENT))
    grays.append(current)
    output = np.empty((H,W,C),np.uint8)
    def store(i,x,scale):
        output[:,:,i] = np.clip(128+x*scale,0,255)
    def detail(x):
        return cv2.blur(cv2.absdiff(x,cv2.blur(x,(7,7))),(5,5))
    prior = detail(grays[0])
    for j,(a,b) in enumerate(zip(grays,grays[1:])):
        change = cv2.subtract(b,a,dtype=cv2.CV_32F)
        low = cv2.resize(change,(10,7),interpolation=cv2.INTER_AREA)
        drift = cv2.resize(cv2.GaussianBlur(low,(3,3),0),(W,H))
        store(2*j,change-np.clip(drift,-35,35),6.)
        texture = detail(b)
        store(2*j+1,cv2.subtract(prior,texture,dtype=cv2.CV_32F),13.)
        prior = texture
    output[:,:,-2] = current
    store(C-1,cv2.subtract(frames[-1][0][:,:,0],frames[-1][0][:,:,2],dtype=cv2.CV_32F),1.5)
    return output


def init():
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)


def packet(job):
    src,path,plan,seq,start = job
    dest = path/'parts'/(seq[start]['digest']+'.json')
    frames = {}
    output = []
    old = json.loads(dest.read_bytes()) if dest.exists() else None
    if old is not None:
        require(old['plan']==plan and len(old['rows'])==len(seq)-start,'Stale partial clip')
    for i,r in enumerate(seq):
        frames[i] = source.image(src,r)
        frames.pop(i-N,None)
        if i<start:
            continue
        history = sequence(seq,i)
        row = dict(key=r['digest'],refs=[seq[h]['digest'] for h in history[:-1]])
        file = path/'clips'/row['key']
        if old is None:
            feature = encode([frames[h] for h in history]) if history else None
            row['state'] = 'ok' if feature is not None else ('unstable' if history else 'history')
            if feature is not None:
                row['sha'] = maps.store(file,feature.tobytes())
        else:
            saved = old['rows'][i-start]
            require(saved['key']==row['key'] and saved['refs']==row['refs'],'Mismatched clip')
            require(saved['state'] in (('ok','unstable') if history else ('history',)),'Invalid state')
            if saved['state']=='ok':
                require(source.file_sha(file)==saved['sha'] and file.stat().st_size==W*H*C,'Damaged clip')
            row = saved
        output.append(row)
    maps.seal(dest,dict(plan=plan,rows=output))
    return output


def spec(part,rows):
    return dict(frames=maps.digest(json.dumps(rows,sort_keys=True).encode()),part=part,
                code=[source.file_sha(Path(f)) for f in (__file__,source.__file__)],
                cv=cv2.__version__,numpy=np.__version__,geometry=[W,H,C])


def load(path,r):
    require(r['state']=='ok','No usable clip')
    raw = maps.checked(path/'clips'/r['key'],r['sha'])
    return np.frombuffer(raw,np.uint8).reshape(H,W,C)


def check(rows,entries):
    j = 0
    for seq in source.partition(rows):
        for i,r in enumerate(seq):
            item = entries[j]
            history = sequence(seq,i)
            require(r['digest']==item['key'] and item['refs']==[seq[k]['digest'] for k in history[:-1]],
                    'Wrong time or camera')
            require(item['state'] in (('ok','unstable') if history else ('history',)),'Bad state')
            j += 1
    require(j==len(entries),'Extra frame')


def read(root,part):
    _,rows = dataset(root,part)
    path = root/HOME/part
    plan = maps.digest((path/'plan.json').read_bytes())
    require(spec(part,rows)==json.loads((path/'plan.json').read_bytes()),'Input recipe changed')
    data = json.loads((path/'index.json').read_bytes())
    require(data['plan']==plan and len(data['rows'])==len(rows),'Different exposure count')
    check(rows,data['rows'])
    return rows,data['rows']


def build(root,part,pool):
    src,rows = dataset(root,part)
    path = root/HOME/part
    plan = maps.seal(path/'plan.json',spec(part,rows))
    jobs = []
    for seq in source.partition(rows):
        for i in range(0,len(seq),BATCH):
            start = max(0,i+1-N)
            jobs.append((src,path,plan,seq[start:i+BATCH],i-start))
    result = []
    for batch in pool.map(packet,jobs):
        result.extend(batch)
        if len(result)//250!=(len(result)-len(batch))//250:
            print(part,len(result),'/',len(rows),flush=True)
    check(rows,result)
    pin = maps.seal(path/'index.json',dict(plan=plan,rows=result))
    print(part,'usable',sum(x['state']=='ok' for x in result),len(rows),pin,flush=True)


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('parts',nargs='+',choices=PARTS)
    cli.add_argument('--workers',type=int,default=10,choices=range(1,19))
    args = cli.parse_args()
    with ProcessPoolExecutor(args.workers,initializer=init) as executor:
        for part in args.parts:
            build(args.root.resolve(),part,executor)
