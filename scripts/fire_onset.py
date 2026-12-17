"""Causal one-minute background scan. Offline images only, no service access."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
import argparse
import json
import os

import cv2
import numpy as np

FILES = dict(train='74bd084f815471db1e057b9235868ccd44e5b18f45a4c7ef14d5261bf11404b1',
             valid='4c664593ff66e00da711e11404379a02b1a41a70cbed661a6e49a4fe977b5142',
             timeline='30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc')
SIZE = (1024,768)


def require(ok, why):
    if not ok:
        raise ValueError(why)


def fingerprint(src):
    return sha256(src).hexdigest()


def serialize(x):
    return json.dumps(x,sort_keys=True,allow_nan=False,separators=(',',':')).encode()


def read(path,checksum=None):
    b=path.read_bytes()
    require(not checksum or fingerprint(b)==checksum,'Input changed: '+path.name)
    return json.loads(b)


def lock(path,data):
    raw=serialize(data)
    if path.exists():
        require(raw==path.read_bytes(),'Frozen file differs: '+path.name)
        return
    tmp=path.with_suffix('.partial')
    tmp.write_bytes(raw)
    tmp.replace(path)


def references(rows):
    """No cross-view fills, reversal, stale pairs or repeated images."""
    require(len({(r['site'],r['group']) for r in rows})==1,'Mixed views')
    result={}
    seen={}
    for r in rows:
        now=r['stamp']
        require(not seen or now>max(seen),'Check camera clock')
        stamps=[]
        used={r['digest']}
        for lag in range(60,421,60):
            choices=[t for t in seen if abs(t-(now-lag))<=12 and seen[t]['size']==r['size']
                     and seen[t]['digest'] not in used]
            if not choices:
                continue
            stamp=min(choices,key=lambda t:(abs(t-(now-lag)),t))
            stamps.append(stamp)
            used.add(seen[stamp]['digest'])
        result[now]=stamps
        seen[now]=r
    return result


def decode(root,row):
    p=(root/row['file']).resolve()
    require(p.is_relative_to(root),'Unexpected JPEG path')
    raw=p.read_bytes()
    require(fingerprint(raw)==row['digest'],'Image changed')
    img=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    require(img is not None and list(img.shape[1::-1])==row['size'],'Size mismatch')
    img=cv2.resize(img,SIZE,interpolation=cv2.INTER_AREA)
    gray=cv2.cvtColor(img,cv2.COLOR_BGR2GRAY)
    return gray,cv2.pyrDown(gray),img


def shift(now,old):
    pts=cv2.goodFeaturesToTrack(old,180,.012,16)
    if pts is None or len(pts)<16:
        return None
    pts2,ok,err=cv2.calcOpticalFlowPyrLK(old,now,pts,None,winSize=(21,21),maxLevel=2)
    if pts2 is None:
        return None
    valid=(ok[:,0]>0)&(err[:,0]<20)
    if valid.sum()<max(12,len(pts)*.4):
        return None
    changes=(pts2-pts)[valid,0]
    center=np.median(changes,axis=0)
    inliers=np.linalg.norm(changes-center,axis=1)<1.3
    if (inliers.mean()<.7 or np.max(np.abs(center))>8
            or np.ptp(pts[valid,0][inliers,0])<now.shape[1]*.3):
        return None
    return np.median(changes[inliers],axis=0)*2


def corrected(frame,past,delta):
    """Interpolate broad exposure drift and avoid novel borders after registration."""
    x,y=delta
    aligned=cv2.warpAffine(past,np.float32([[1,0,x],[0,1,y]]),SIZE,dst=frame.copy(),
                           borderMode=cv2.BORDER_TRANSPARENT)
    diff=cv2.subtract(frame,aligned,dtype=cv2.CV_32F)
    offset=cv2.resize(diff,(16,12),interpolation=cv2.INTER_AREA)
    residual=diff-cv2.resize(np.clip(offset,-28.,28.),SIZE)
    return cv2.GaussianBlur(residual,(9,9),1.8)


FEATURES = dict(train='750904e9349ebd21c142927ee31d0829761bdd2351c93aed43ceb6477ac66865',
                valid='5cce635de8754de4545c1a34f543aa648b0f8162e5beb668fb4e0879d7022588',
                timeline='ffb2aba375c5c5f9cbd6d37540b6fdf86396eb5705ef4f6cc8c9a5969ef11da9')


def regions(frame,residuals,anchors):
    """Measure the rise in each unthresholded proposal against recent local motion."""
    gray,_,rgb=frame
    out=[]
    for anchor in anchors:
        l,t,r,b=np.array(anchor['box'])*[1024,768,1024,768]
        x,y=(l+r)/2,(t+b)/2
        w,h=max(8,r-l),max(8,b-t)
        sx,ex=max(0,int(x-w*1.35)),min(1024,int(x+w*1.35)+1)
        sy,ey=max(0,int(y-h*1.35)),min(768,int(y+h*1.35)+1)
        yy,xx=np.ogrid[sy:ey,sx:ex]
        radius=np.maximum(abs(yy-y)/h,abs(xx-x)/w)
        inside=radius<=.5
        ring=radius>=.8
        patch=np.stack([v[sy:ey,sx:ex] for v in residuals])
        patch-=np.median(patch[:,ring],axis=1)[:,None,None]
        mean=patch.mean(axis=0)
        scatter=patch.std(axis=0)
        z=mean/(1.5+scatter)
        strength=np.abs(z)
        before,stripe=strength[inside],strength[ring]
        signs=1 if z[inside].max()>-z[inside].min() else -1
        a=signs*mean[inside]
        trace=signs*patch[:,inside].mean(axis=1)
        p=gray[sy:ey,sx:ex][inside]
        colors=rgb[sy:ey,sx:ex][inside].astype('float32')
        weights=np.square(strength.clip(0,6))/(1+np.square(radius*1.65))
        total=weights.sum()+1e-5
        dx=float(np.sum(weights*(xx-x)/w)/total)
        dy=float(np.sum(weights*(yy-y)/h)/total)
        wx=float(np.sqrt(np.sum(weights*((xx-x)/w-dx)**2)/total))
        wy=float(np.sqrt(np.sum(weights*((yy-y)/h-dy)**2)/total))
        stability=before.mean()/(.35+stripe.mean())
        compact=before.max()/(.6+stripe.max())
        coverage=(before>1.).mean()
        original=anchor['features']
        raw=[*original[:18],signs,p.mean(),p.std(),np.mean(np.ptp(colors,axis=1)),
             np.mean(colors[:,0]-colors[:,2]),a.mean(),a.std(),a.max(),a.min(),
             np.mean(scatter[inside]),trace[0],trace.mean(),trace.std(),trace.min(),trace.max(),
             trace[0]/max(1.,abs(trace.mean())),np.mean(trace>0),before.mean(),before.max(),
             stripe.mean(),stripe.max(),stability,compact,coverage,(stripe>1.).mean(),
             np.mean(z[inside]>1.),np.mean(z[inside]<-1.),abs(dx),abs(dy),wx,wy,
             stability*original[6],compact*original[6],np.log(w/h),min(w,h)/max(w,h)]
        refine=[np.log(w),np.log(h),dx,dy,wx,wy,stability,compact,coverage]
        out.append(dict(box=anchor['box'],features=np.round(np.asarray(raw,dtype=float),6).tolist(),
                        refine=np.round(np.asarray(refine,dtype=float),6).tolist()))
    return out


def scan(frame,past,anchors):
    if len(past)<4:
        return 'history',[]
    residuals=[]
    for earlier in past:
        motion=shift(frame[1],earlier[1])
        if motion is None:
            return 'unstable',[]
        residuals.append(corrected(frame[0],earlier[0],motion))
    return 'ready',regions(frame,residuals,anchors)


def group_scan(args):
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)
    root,rows,path,identity=args
    if path.exists():
        result=read(path)
        require(result['identity']==identity and result['checksum']==fingerprint(serialize(result['rows'])),
                'Checkpoint changed')
        return result['rows']
    refs=references(rows)
    cache={}
    out=[]
    for r in rows:
        now=r['stamp']
        cache={t:v for t,v in cache.items() if t>=now-432}
        cache[now]=decode(root,r)
        if not r['use']:
            continue
        past=refs[now]
        anchor=r['anchor']
        state,choices=anchor['state'],[]
        if state=='ready':
            state,choices=scan(cache[now],[cache[t] for t in past],anchor['choices'])
        out.append(dict(group=r['group'],stamp=now,key=r['digest'],history=past,state=state,choices=choices))
    lock(path,dict(rows=out,identity=identity,checksum=fingerprint(serialize(out))))
    return out


def extract(root,history,work,name,workers):
    require(1<=workers<=5,'Up to five CPU workers')
    source=read(history/(name+'.json'),FILES[name])
    tag='test' if name=='timeline' else name
    old=read(history/(tag+'.features.json'),FEATURES[name])
    anchors={r['key']:r for r in old}
    index={(r['group'],r['digest']):r['stamp'] for r in source}
    require(len(anchors)==len(old),'Repeated forecast')
    groups=defaultdict(list)
    for row in source:
        use=row.get('target',True)
        anchor=anchors.pop(row['digest']) if use else None
        if anchor:
            require(anchor['stamp']==row['stamp'] and anchor['group']==row['group'],'Anchor time')
            stamps=[row['stamp']]+[index[(row['group'],d)] for d in anchor['previous']]
            require(all(255<=a-b<=345 for a,b in zip(stamps,stamps[1:])), 'Invalid old reference')
        groups[row['group']].append(dict(use=use,anchor=anchor,**{k:row[k] for k in
                                      ('site','group','stamp','file','size','digest')}))
    require(not anchors,'Extra anchor')
    code=fingerprint(Path(__file__).read_bytes())
    dest=work/'cache'
    dest.mkdir(exist_ok=True,parents=True)
    tasks=[]
    for group,rows in sorted(groups.items()):
        key=fingerprint(serialize([code,FILES[name],group]))
        tasks.append((root.resolve(),sorted(rows,key=lambda x:x['stamp']),dest/(key+'.json'),key))
    result=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i,items in enumerate(pool.map(group_scan,tasks),1):
            result.extend(items)
            lock_status=work/(name+'.status')
            lock_status.write_text(f'{i}/{len(tasks)} groups, {len(result)} frames')
    lock(work/(name+'.scan.json'),dict(raw=FILES[name],code=code,rows=result,
                                       checksum=fingerprint(serialize(result))))
    print(name,len(result),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    for field in ('root','history','work'):
        parser.add_argument(field,type=Path)
    parser.add_argument('name',choices=list(FILES))
    parser.add_argument('--workers',type=int,default=3)
    extract(**vars(parser.parse_args()))
