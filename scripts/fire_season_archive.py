"""Collect identified historic camera clips. Never use a live feed or infer fire absence."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import re
import time

from scripts.fire_watchday import timestamps as complete_clock, ZONE, CREDIT, LICENSE, CDN
from scripts.fire_feature_maps import seal, store, digest, checked

# Full footage of a quarter is retained even when only a few minutes have visible background.
ADAPT = (
    ('bh-w', '20260115', 6), ('rm-n', '20260413', 3),
    ('bh-w', '20260721', 6), ('rm-n', '20261012', 3),
    ('hp-w', '20260219', 4), ('pi-e', '20260514', 6),
    ('hp-w', '20260813', 3), ('pi-e', '20261117', 5),
)
FULL_DAYS = (
    ('ihvy-n','20261021'), ('chino-n','20261118'),
    ('sedgwick-n','20261209'), ('signal-n','20261210'),
)
SAMPLING = {
    'learn': (ADAPT[3], ADAPT[7], ('hp-w','20261020',6), ('bh-w','20261110',4)),
    'calibrate': (('bl-e','20261124',3),('bl-e','20261124',4),
                  ('mg-w','20261208',5),('mg-w','20261208',6)),
    **{site:tuple((site,day,n) for n in range(1,9)) for site,day in FULL_DAYS},
}


def timestamps(raw, q, date):
    """Account for two absent minutes without fabricating observations."""
    if (date,q,digest(raw))!=('20261209',6,'d033b1dd7a497740863058d389f2c0162f77be2bb698167278ef564a2530ad83'):
        return complete_clock(raw,q,date)
    schedule=[i for i in range(900,1080) if i not in (916,917)]
    values=[int(line.removesuffix('.jpg')) for line in raw.decode('ascii').splitlines()]
    for stamp,i in zip(values,schedule,strict=True):
        t=datetime.fromtimestamp(stamp,ZONE)
        if t.strftime('%Y%m%d')!=date or t.hour*60+t.minute!=i:
            raise ValueError('Wrong archive gap')
    return values


def name(row):
    site, date, q = row
    if not re.fullmatch('[a-z0-9]+-[nesw]',site) or not 1<=q<=8:
        raise ValueError('Unexpected camera or quarter')
    when=datetime.strptime(date,'%Y%m%d').replace(tzinfo=ZONE)
    if when.year!=2026 or when+timedelta(days=3)>=datetime.now(timezone.utc):
        raise ValueError('Historical days only')
    return f'{date}_{site}-mobo-c_Q{q}'


def fetch(session, url, maximum):
    import requests
    for attempt in range(3):
        time.sleep(2+attempt*3)
        try:
            with session.get(url,stream=True,allow_redirects=False,timeout=(12,70),
                             headers={'Accept-Encoding':'identity'}) as res:
                if res.status_code in (429,502,503,504):
                    raise requests.ConnectionError('Retryable archive response')
                if res.status_code!=200:
                    raise ValueError('Archive unavailable, HTTP '+str(res.status_code))
                n=int(res.headers.get('Content-Length',0))
                if not 0<n<=maximum:
                    raise ValueError('Missing or unexpected object size')
                raw=res.raw.read(n+1)
                if len(raw)!=n:
                    raise requests.ConnectionError('Truncated recording')
                return raw
        except requests.RequestException:
            if attempt==2:
                raise


def clips(root,row,session=None):
    slug=name(row)
    cam,date,q=row
    base=f'{CDN}hpwren-cameras/{cam}-mobo-c/{date[:4]}/{date}/'
    urls=[(slug+'.txt',5500),(f'Q{q}.mp4',180*1024**2)]
    folder=root/slug
    items=[]
    for fname,limit in urls:
        file=folder/fname
        if not file.exists():
            if session is None:
                raise FileNotFoundError('Missing '+slug+'/'+fname)
            blob=fetch(session,base+fname,limit)
            if fname.endswith('.txt'):
                timestamps(blob,q,date)
            elif blob[4:8]!=b'ftyp':
                raise ValueError('Wrong archive format')
            store(file,blob)
        blob=file.read_bytes()
        if not 0<len(blob)<=limit:
            raise ValueError('Bad object size')
        items.append(dict(url=base+fname,sha=digest(blob),bytes=len(blob)))
    clock=timestamps((folder/urls[0][0]).read_bytes(),q,date)
    receipt=seal(folder/'source.json',dict(credit=CREDIT,license=LICENSE,items=items,local='America/Los_Angeles'))
    return folder,clock,receipt


def decode(folder,clock,pin,row):
    import cv2
    cam,date,q=row
    site=cam.split('-')[0]
    group=date+'_'+cam+'-mobo-c'
    marker=folder/'frames.json'
    if marker.exists():
        old=json.loads(marker.read_bytes())
        if old['source']!=pin or old['decoder']!=cv2.__version__:
            raise ValueError('Changed recording or decoder')
        for stamp,frame in zip(clock,old['frames'],strict=True):
            if frame['stamp']!=stamp or frame['group']!=group or frame['file']!=f'{name(row)}/frames/{stamp}.jpg':
                raise ValueError('Changed frame identity')
            checked(folder.parent/frame['file'],frame['digest'])
        return old['frames']
    cap=cv2.VideoCapture(str(folder/f'Q{q}.mp4'),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,2])
    dims=None
    frames=[]
    try:
        for stamp in clock:
            ok,image=cap.read()
            if not ok:
                raise ValueError('Missing decoded frame')
            h,w=image.shape[:2]
            if dims is None:
                dims=(w,h)
            if dims!=(w,h) or w<1200 or h<720 or max(w,h)>6144:
                raise ValueError('Invalid or unstable frame geometry')
            size=[1536,round(1536*h/w)]
            small=cv2.resize(image,tuple(size),interpolation=cv2.INTER_AREA)
            ok,buf=cv2.imencode('.jpg',small,[cv2.IMWRITE_JPEG_QUALITY,95])
            if not ok:
                raise ValueError('Encoding failed')
            file=folder/'frames'/f'{stamp}.jpg'
            key=store(file,buf.tobytes())
            frames.append(dict(site=site,group=group,file=file.relative_to(folder.parent).as_posix(),
                               size=size,digest=key,stamp=stamp))
        if cap.read()[0]:
            raise ValueError('Extra frames')
    finally:
        cap.release()
    seal(marker,dict(source=pin,decoder=cv2.__version__,original_size=dims,frames=frames))
    return frames


def collect(root,role,rows,download=False):
    import cv2
    import requests
    cv2.setNumThreads(1)
    locked=seal(root/(role+'-plan.json'),dict(segments=[name(r) for r in rows],role=role,
        exposure='unknown',language='local civil time',credit=CREDIT,conditions=LICENSE))
    archive=[]
    with requests.Session() as session:
        for row in rows:
            folder,clock,pin=clips(root,row,session if download else None)
            frames=decode(folder,clock,pin,row)
            archive.append(dict(segment=name(row),pin=pin,index=digest((folder/'frames.json').read_bytes())))
            print(name(row),len(frames),len({f['digest'] for f in frames}),flush=True)
    print('receipt',seal(root/(role+'.json'),dict(plan=locked,segments=archive)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--fetch',action='store_true')
    parser.add_argument('--roles',nargs='+',choices=tuple(SAMPLING),default=list(SAMPLING))
    args=parser.parse_args()
    seal(args.folder/'sampling.json',{k:[name(x) for x in v] for k,v in SAMPLING.items()})
    failed=[]
    for role in args.roles:
        try:
            collect(args.folder,role,SAMPLING[role],args.fetch)
        except (OSError,ValueError) as error:
            print(role,type(error).__name__,str(error)[:110],flush=True)
            failed.append(role)
    if failed:
        raise SystemExit('Incomplete archives '+','.join(failed))
