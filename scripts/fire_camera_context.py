"""Compare a smoke candidate with areas selected entirely from the preceding camera history."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
import json
import os
import sys

from scripts import fire_cite_score as cite, fire_short_score as short
from scripts import fire_tube_boxes as boxes, fire_tube_score as tracks
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_short_review import COMPARISON

# The packet contains only relative time, photo hashes and previously frozen responses.
POLICY = dict(previous=3,max_age=180,max_gap=120,peers=7,min_peers=4,side=1280,
              upper_quartile=.75,training=False,acceptance=False,field_evidence=False)


def selections(short_dir, long_dir, tube_dir):
    reference = verified_json(short_dir/'paired.json',COMPARISON)
    sources = verified_json(short_dir/'images.json',short.IMAGES)['entries']
    keys = {v['file']:v['sha256'] for v in sources.values()}
    metadata = verified_json(long_dir/'comparison.json',boxes.LEGACY)
    idx = verified_json(long_dir/'replay/index.json',metadata['predictions'])
    photos = verified_json(long_dir/'frames.json',cite.FRAMES)['entries']
    tracker = verified_json(tube_dir/'temporal/index.json',tracks.INDEX)['views']
    out = {}
    for key,panel in reference['panels'].items():
        first = panel['frames'][0]['t']
        rows = [dict(file=f['file'],sha=keys[f['file']],t=f['t']-first,
                     temporal=f['methods']['temporal']['box']) for f in panel['frames']]
        out[key] = dict(slot=0,rows=rows)
    for item in metadata['records']:
        if not item['retained'] or item['split'] not in ('train','val'):
            continue
        key = item['key']
        info = photos[key]
        check(key not in out and all(s.startswith(('pyronear2025/data/train/','pyronear2025/data/val/'))
                                     for s in info['source']), 'Not a development view')
        raw = cite.packet(long_dir/'replay',key,info,cite.RUN,idx['views'][key])
        rows = []
        for sample,file,at in zip(raw,info['frames'],info['time'],strict=True):
            check(at==sample['epoch'] and file['sha256']==sample['sha256'],'Clock or image mismatch')
            temporal = sample['temporal']
            rows.append(dict(file=file['file'],sha=sample['sha256'],t=at,
                             temporal=temporal['box'] if temporal['response'] else None))
        out[key] = dict(slot=1,rows=rows)
    for key,sha in tracker.items():
        packet = verified_json(tube_dir/'temporal'/(key+'.json'),sha)['value']
        check(packet['key']==key and packet['run']==tracks.PLAN,'Mismatched temporal track')
        for row,vote in zip(out[key]['rows'],packet['rows'],strict=True):
            check(vote['t']==row['t'],'Different exposure')
            row['track'] = next((h['current'] for h in vote['all'] if h['current']),None)
    check(len(out)==286 and sum(len(v['rows']) for v in out.values())==10693, 'Incomplete development data')
    return out


def previous(rows,i):
    previous_time = rows[i]['t']
    seen = {rows[i]['sha']}
    selected = []
    for j in range(i-1,-1,-1):
        row = rows[j]
        check(row['t']<previous_time,'Non-increasing capture clock')
        if previous_time-row['t']>POLICY['max_gap'] or rows[i]['t']-row['t']>POLICY['max_age']:
            break
        previous_time = row['t']
        if row['sha'] not in seen:
            selected.append(j)
            seen.add(row['sha'])
        if len(selected)==POLICY['previous']:
            break
    return selected


def align(image,current):
    """Estimate camera movement from distributed, two-way consistent landmarks."""
    import cv2
    import numpy as np
    if image.shape!=current.shape:
        return None
    h,w = image.shape
    scale = .5
    a,b = [cv2.resize(x,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
           for x in (current,image)]
    mask = np.zeros_like(a)
    mask[round(h*.045):round(h*.46),round(w*.025):round(w*.475)] = 255
    points = cv2.goodFeaturesToTrack(a,240,.01,10,mask=mask)
    if points is None or len(points)<25:
        return None
    dest,ok,_ = cv2.calcOpticalFlowPyrLK(a,b,points,None,maxLevel=2)
    back,reverse,_ = cv2.calcOpticalFlowPyrLK(b,a,dest,None,maxLevel=2)
    take = ((ok & reverse).ravel()==1)&(np.linalg.norm(back-points,axis=2).ravel()<1.)
    p,q = points[take].reshape(-1,2),dest[take].reshape(-1,2)
    if len(p)<25:
        return None
    shift = np.median(q-p,axis=0)
    good = np.linalg.norm(q-p-shift,axis=1)<1.
    if good.sum()<max(25,.65*len(p)) or np.linalg.norm(shift)>3:
        return None
    span = np.ptp(p[good],axis=0)
    if span[0]<w*.17 or span[1]<h*.05:
        return None
    x,y = shift/scale
    return cv2.warpAffine(image,np.float32([[1,0,-x],[0,1,-y]]),(w,h),borderMode=cv2.BORDER_REPLICATE)


def windows(shape,box):
    h,w = shape
    a,b,r,d = box
    check(0<=a<r<=1 and 0<=b<d<=1,'Invalid location')
    width,height = max(round(w*(r-a)),20),max(round(h*(d-b)),20)
    x,y = round((a+r)*w/2-width/2),round((b+d)*h/2-height/2)
    if y<h*.07 or y+height>h*.94 or x<8 or x+width>w-8:
        return []
    options = [x]
    stride = width+4
    for x0 in range(8,w-width-7,stride):
        if abs(x0-x)>=stride:
            options.append(x0)
    return [(x0,y,width,height) for x0 in options]


def describe(gray,locations):
    import cv2
    import numpy as np
    out = []
    for x,y,w,h in locations:
        patch = gray[y:y+h,x:x+w]
        strength = cv2.magnitude(cv2.Sobel(patch,cv2.CV_32F,1,0),cv2.Sobel(patch,cv2.CV_32F,0,1))
        out.append([float(patch.mean()),float(strength.mean())])
    return np.asarray(out)


def choose(old):
    """Only past luminance, edge strength and changes participate in peer selection."""
    import numpy as np
    baseline = np.median(old,axis=0)
    if baseline[0,1]<4:
        return []
    distance = np.mean(np.abs(old-old[:,0:1,:]),axis=0)
    drift = np.abs((old[0]-old[-1])-(old[0,0]-old[-1,0]))
    cost = ((distance+.5*drift)/[24.,max(6.,baseline[0,1]*.5)]).sum(axis=1)
    order = np.argsort(cost[1:],kind='stable')+1
    return [int(j) for j in order if cost[j]<=2. and baseline[j,1]>=4][:POLICY['peers']]


def change(old,new,peers):
    import numpy as np
    base = np.median(old,axis=0)
    delta = np.column_stack((new[:,0]-base[:,0],(base[:,1]-new[:,1])/np.maximum(base[:,1],4)))
    target = delta[0]
    upper = np.quantile(delta[peers],POLICY['upper_quartile'],axis=0)
    strong = target>np.maximum(upper,0.)
    return dict(bright=float(target[0]),fade=float(target[1]),upper=upper.tolist(),
                bright_local=bool(strong[0]),fade_local=bool(strong[1]))


def assess(current,aligned,box):
    import numpy as np
    regions = windows(current.shape,box)
    if len(regions)<=POLICY['min_peers']:
        return dict(state='extent')
    old = np.asarray([describe(im,regions) for im in aligned])
    peers = choose(old)
    if len(peers)<POLICY['min_peers']:
        return dict(state='texture')
    measured = describe(current,regions)
    return dict(state='measured',area=regions[0],controls=[regions[j] for j in peers],
                **change(old,measured,peers))


def packet(root,key,seq,target,plan):
    import cv2
    import numpy as np
    cv2.setNumThreads(1)
    path = target/(key+'.json')
    rows = seq['rows']
    @lru_cache(maxsize=5)
    def open_frame(index):
        raw = boxes.read(root,rows[index])
        image = cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_GRAYSCALE)
        check(image is not None,'Unreadable camera frame')
        h,w = image.shape
        if w>POLICY['side']:
            image = cv2.resize(image,(POLICY['side'],round(h*POLICY['side']/w)),interpolation=cv2.INTER_AREA)
        return image

    if path.exists():
        data = json.loads(path.read_bytes())
        value = data['value']
        check(data['digest']==digest(boxes.bench.encode(value)) and value['key']==key and value['plan']==plan,
              'Changed checkpoint')
        for frame in rows:
            boxes.read(root,frame)
    else:
        evidence = []
        for i,row in enumerate(rows):
            candidates = {m:row[m] for m in ('temporal','track') if row.get(m)}
            if not candidates:
                continue
            history = previous(rows,i)
            current = open_frame(i)
            aligned = [v for j in history if (v:=align(open_frame(j),current)) is not None]
            status = 'cold' if not history else 'motion'
            info = {name:assess(current,aligned,box) if aligned else dict(state=status)
                    for name,box in candidates.items()}
            evidence.append(dict(frame=i,t=row['t'],history=history,matched=len(aligned),info=info))
        value = dict(key=key,plan=plan,results=evidence)
        publish(path,dict(value=value,digest=digest(boxes.bench.encode(value))))
    return key,boxes.dict_digest(path)


def run(short_dir,long_dir,tube_dir,target,workers):
    import cv2
    import numpy as np
    check(1<=workers<=5,'Invalid worker count')
    target.mkdir(mode=0o700,exist_ok=True)
    check(target.resolve()==target.absolute() and not target.stat().st_mode&0o077, 'Private output required')
    series = selections(short_dir,long_dir,tube_dir)
    publish(target/'inputs.json',series)
    publish(target/'plan.json',dict(policy=POLICY,inputs=boxes.dict_digest(target/'inputs.json'),
                                    code=boxes.dict_digest(Path(__file__)),cv=cv2.__version__,numpy=np.__version__))
    plan = boxes.dict_digest(target/'plan.json')
    index = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        tasks = [pool.submit(packet,(short_dir,long_dir)[seq['slot']],k,seq,target,plan) for k,seq in series.items()]
        for future in as_completed(tasks):
            key,sha = future.result()
            index[key] = sha
            if len(index)%25==0:
                print(len(index),flush=True)
    publish(target/'index.json',dict(plan=plan,packets=index))
    print(boxes.dict_digest(target/'index.json'))


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:5]),int(sys.argv[5]))
