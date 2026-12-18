"""Native camera pixels and independent local changes. This pass does not read outcome labels."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
import os

import cv2
import numpy as np
from scripts import fire_motion_frames as clips
from scripts.fire_onset import fingerprint,read,serialize,require

HOME='原片时空复核'
DEV=('train','valid','ridge')
EVENTS=('timeline','fresh','extra')
DAYS=('clear','watch',*clips.shift.PARTS,'reserved')
CONTROL='7ceb918a82880dca3dcb2c48313eb85004840d9b9f42223d4da7d3542e22e1f9'
# Lags in seconds, with non-overlapping bounds.
HISTORY=((60,30,100),(180,110,210),(330,270,400),(600,540,720),(840,730,940))
EDGE=96
SEMANTIC=5
CHANGE=7
BLOCK=32
CHANNELS=1+len(HISTORY)


def prior(seq,i):
    current=seq[i]
    refs=[]
    for target,lo,hi in HISTORY:
        points=[(abs(current['stamp']-r['stamp']-target),j) for j,r in enumerate(seq[:i])
                if r['group']==current['group'] and r['size']==current['size']
                and lo<=current['stamp']-r['stamp']<=hi]
        if not points:
            return []
        refs.append(min(points)[1])
    if any(seq[j]['size']!=current['size'] or seq[j]['group']!=current['group']
           or not 0<seq[j]['stamp']-seq[j-1]['stamp']<=150 for j in range(refs[-1]+1,i+1)):
        return []
    return refs


def prepare(img):
    height,width=img.shape
    # Select broadly distributed landmarks at lower resolution, then track
    # their original camera pixels rather than rescaling a fitted displacement.
    small=cv2.resize(img,(768,512),interpolation=cv2.INTER_AREA)
    pts=cv2.goodFeaturesToTrack(small,260,.008,12)
    if pts is None or len(pts)<16:
        return None
    coords=pts*np.float32([width/768,height/512])
    return coords


def displacement(now,old,points):
    if points is None:
        return None
    found,ok,err=cv2.calcOpticalFlowPyrLK(now,old,points,None,winSize=(21,21),maxLevel=2)
    if found is None:
        return None
    good=(ok[:,0]>0)&(err[:,0]<25)
    if good.sum()<max(14,.25*len(points)):
        return None
    delta=(points-found)[good,0,:]
    shift=np.median(delta,axis=0)
    support=np.linalg.norm(delta-shift,axis=1)<1.8
    if support.sum()<max(12,len(delta)*.5) or np.linalg.norm(shift)>now.shape[1]*.012:
        return None
    if np.ptp(points[good,0,0][support])<now.shape[1]*.25:
        return None
    return np.median(delta[support],axis=0)


def align(images):
    current=images[0]
    features=prepare(current)
    aligned=[current]
    for old in images[1:]:
        v=displacement(current,old,features)
        if v is None:
            return None
        # Never synthesize a change by comparing the camera border to black.
        a=cv2.warpAffine(old,np.float32([[1,0,v[0]],[0,1,v[1]]]),current.shape[::-1],
                         borderMode=cv2.BORDER_REPLICATE)
        aligned.append(a)
    return aligned


def proposals(frames):
    """Rank changes across the full field, even when neither detector provides a box."""
    h,w=frames[0].shape
    # Accumulate intensity over 4x4 native footprints after full-resolution
    # registration. Slow variation in earlier intervals estimates local noise.
    a,b,c,d,e,f=[cv2.resize(x,(w//4,h//4),interpolation=cv2.INTER_AREA).astype(np.float32) for x in frames]
    older=(d+e+f)/3
    delta=a-older
    recent=a-b
    noise=(cv2.absdiff(c,d)+cv2.absdiff(d,e)+cv2.absdiff(e,f))/3
    picks=[]
    for n in (5,11,23):
        def center(x):
            return cv2.blur(x,(n,n))-cv2.blur(x,(n*4+1,n*4+1))
        now=center(delta)
        flash=center(recent)
        quiet=cv2.blur(noise,(n*2+1,n*2+1))
        significance=(np.abs(now)+.35*np.maximum(np.sign(now)*flash,0))/(4+quiet)
        # Do not chase date overlays or edge interpolation.
        pad=max(5,n//2)
        significance[:pad]=significance[-pad:]=0
        significance[:,:pad]=significance[:,-pad:]=0
        for _ in range(CHANGE):
            _,v,_,(x,y)=cv2.minMaxLoc(significance)
            if v<.12:
                break
            picks.append((v,(x+.5)*w/a.shape[1],(y+.5)*h/a.shape[0],n*4.))
            cv2.circle(significance,(x,y),2*n,0,-1)
    selected=[]
    for score,x,y,size in sorted(picks,reverse=True):
        if all((x-u)**2+(y-v)**2>=max(40,size,r)**2 for _,u,v,r in selected):
            selected.append((score,x,y,size))
        if len(selected)>=CHANGE:
            break
    return selected


def windows(frames,boxes):
    h,w=frames[0].shape
    regions=[]
    for p,(x,y,u,v) in boxes[:SEMANTIC]:
        size=np.sqrt((u-x)*w*(v-y)*h)
        regions.append(('detector',p,(x+u)*w/2,(y+v)*h/2,float(size)))
    regions.extend(('motion',*s) for s in proposals(frames))
    tiles=[]
    anchors=[]
    for method,score,x,y,size in regions:
        side=max(96.,min(.5*min(w,h),size*5.))
        d=side/EDGE
        transform=np.float32([[d,0,x-side/2+d*.5-.5],[0,d,y-side/2+d*.5-.5]])
        tile=np.stack([cv2.warpAffine(img,transform,(EDGE,EDGE),
            flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP,borderMode=cv2.BORDER_REFLECT_101) for img in frames])
        tiles.append(tile)
        anchors.append(dict(method=method,score=score,rect=[(x-side/2)/w,(y-side/2)/h,side/w,side/h]))
    raw=np.asarray(tiles,dtype=np.uint8).tobytes()
    return anchors,raw


def package(job):
    source,dest,number,plan,rows,steps=job
    path=dest/f'{number:05d}.json'
    raw=path.with_suffix('.bin')
    if not path.exists():
        cv2.setNumThreads(1)
        @lru_cache(maxsize=56)
        def image(i):
            row=rows[i]
            file=(source/row['file']).resolve()
            require(file.is_relative_to(source),'Bad camera source')
            b=clips.maps.checked(file,row['digest'])
            a=cv2.imdecode(np.frombuffer(b,np.uint8),cv2.IMREAD_GRAYSCALE|cv2.IMREAD_IGNORE_ORIENTATION)
            require(a is not None and list(a.shape[1::-1])==row['size'],'Invalid camera image')
            return a
        metas=[]
        payload=[]
        for i,refs in steps:
            key=rows[i]['digest']
            frames=align([image(j) for j in [i,*refs]]) if refs else None
            anchors=[]
            if frames is not None:
                anchors,blob=windows(frames,rows[i]['boxes'])
                payload.append(blob)
            metas.append(dict(key=key,refs=[rows[j]['digest'] for j in refs],regions=anchors,
                              status='history' if not refs else 'unstable' if frames is None else 'ok'))
        image.cache_clear()
        sha=clips.maps.store(raw,b''.join(payload))
        clips.maps.seal(path,dict(plan=plan,data=sha,rows=metas))
    doc=read(path)
    require(doc['plan']==plan,'Wrong cache')
    size=sum(len(m['regions']) for m in doc['rows'])*EDGE*EDGE*CHANNELS
    require(len(clips.maps.checked(raw,doc['data']))==size,'Incomplete image cache')
    for (i,refs),meta in zip(steps,doc['rows'],strict=True):
        require(rows[i]['digest']==meta['key'] and [rows[j]['digest'] for j in refs]==meta['refs'],
                'Unmatched source or old image')
    return fingerprint(path.read_bytes())


def source_rows(root,part):
    from scripts import fire_canopy_score as score
    if part in DEV:
        pin=score.policy.PINS[part]
    elif part in EVENTS:
        pin=score.PINS['raccoon'][part]
    else:
        pin=read(root/score.net.HOME/'controls.json',CONTROL)['raccoon'][part]
    photos=score.policy.load(root,'raccoon',part,pin)
    return pin,[{k:r[k] for k in ('file','size','group','stamp','digest','boxes')} for r in photos]


def build(root,part,workers):
    dest=root/HOME/part
    source,records=clips.dataset(root,part)
    pin,rows=source_rows(root,part)
    require([{k:v for k,v in r.items() if k!='boxes'} for r in rows]==records,'Changed archive')
    setting=dict(part=part,model=pin,images=fingerprint(serialize(records)),cv=cv2.__version__,
                 numpy=np.__version__,code=fingerprint(Path(__file__).read_bytes()))
    plan=clips.maps.seal(dest/'plan.json',setting)
    jobs=[]
    for seq in clips.source.partition(rows):
        for i in range(0,len(seq),BLOCK):
            steps=[(k,prior(seq,k)) for k in range(i,min(i+BLOCK,len(seq)))]
            jobs.append((source.resolve(),dest,len(jobs),plan,seq,steps))
    hashes=[]
    for sha in workers.map(package,jobs):
        hashes.append(sha)
        if len(hashes)%20==0:
            print(part,len(hashes),len(jobs),flush=True)
    return clips.maps.seal(dest/'index.json',dict(plan=plan,blocks=hashes))


def loaded(root,part,digest,images=True):
    dest=root/HOME/part
    index=read(dest/'index.json',digest)
    info=read(dest/'plan.json',index['plan'])
    source=clips.dataset(root,part)[1]
    require(info['part']==part and info['code']==fingerprint(Path(__file__).read_bytes()) and
            info['images']==fingerprint(serialize(source)),'Old extraction or different camera set')
    expected=[(r['digest'],[group[j]['digest'] for j in prior(group,i)])
              for group in clips.source.partition(source) for i,r in enumerate(group)]
    pos=0
    for number,sha in enumerate(index['blocks']):
        path=dest/f'{number:05d}.json'
        bundle=read(path,sha)
        require(bundle['plan']==index['plan'],'Different pixels')
        data=None
        if images:
            raw=clips.maps.checked(path.with_suffix('.bin'),bundle['data'])
            data=np.frombuffer(raw,np.uint8).reshape(-1,CHANNELS,EDGE,EDGE)
        offset=0
        for r in bundle['rows']:
            require((r['key'],r['refs'])==expected[pos],'Unexpected camera timeline')
            n=len(r['regions'])
            yield r,None if data is None else data[offset:offset+n]
            pos+=1
            offset+=n
        require(data is None or offset==len(data),'Mismatched native crop count')
    require(pos==len(source),'Incomplete native replay')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('parts',nargs='+',choices=DEV+EVENTS+DAYS)
    parser.add_argument('--workers',type=int,default=14)
    args=parser.parse_args()
    os.umask(0o077)
    with ProcessPoolExecutor(args.workers) as pool:
        for part in args.parts:
            print(part,build(args.root.resolve(),part,pool),flush=True)
