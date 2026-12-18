"""Download only the pinned SAINetset validation photos and their annotation files.

Run using the web service's httpx environment. The smoke runtime is always offline.
Source attribution and license are in docs/FIRE_SAI.md and the upstream card.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
from threading import Event
import time
from urllib.parse import quote

REPO = 'SAINetset/SAINetset_v8.0'
REV = 'ff34e4058939ec6ec5d2024bdaf3e58199494372'
INDEX = '356c3709dd6f2bdf209b729784b5c2c27497a5f0048d42357c82726d1973e884'
URL = f'https://huggingface.co/datasets/{REPO}/resolve/{REV}/'


def require(ok, issue):
    if not ok:
        raise ValueError(issue)


def sha(data):
    return sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',',':'), allow_nan=False).encode()


def store(path, data, *, mutable=False):
    if path.exists() and not mutable:
        require(path.read_bytes()==data, 'Refuse to replace an existing result')
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp=path.with_suffix(path.suffix+'.part')
    temp.write_bytes(data)
    temp.replace(path)


def catalog(raw):
    meta=json.loads(raw)
    require(meta['sha']==REV,'Different revision')
    records=sorted((x['rfilename'],x['blobId'],x['size'],x.get('lfs',{}).get('sha256'))
                   for x in meta['siblings'] if x['rfilename'].startswith(('data/val/','data/train/images/'))
                   or x['rfilename']=='README.md')
    require(sha(encode(records))==INDEX,'File list has changed')
    return records


def plan(records):
    training={s for f,_,_,s in records if f.startswith('data/train/images/')}
    labels={f:(oid,n) for f,oid,n,_ in records if f.startswith('data/val/labels/')}
    items=[]
    for f,_,n,s in records:
        if not f.startswith('data/val/images/') or s in training:
            continue
        require(re.fullmatch(r'data/val/images/[a-zA-Z0-9_ ()-]+\.jpe?g',f)
                and re.fullmatch('[0-9a-f]{64}',s) and 0<n<=16_000_000,'Bad validation file')
        label='data/val/labels/'+Path(f).stem+'.txt'
        oid,size=labels[label]
        require(re.fullmatch('[0-9a-f]{40}',oid) and 0<=size<=2048,'Bad label file')
        items.append(dict(f=f,n=n,sha=s,label=label,oid=oid,size=size))
    require(len({x['sha'] for x in items})==len(items),'Duplicate validation photo')
    return items


def load(root):
    raw=(root/'files.json').read_bytes()
    require(sha(raw)==INDEX,'Unverified input list')
    batch=plan(json.loads(raw))
    require(len(batch)==1092,'Incomplete input set')
    return batch


def verify(data, size, digest):
    if len(data)!=size:
        return False
    if len(digest)==64:
        return sha(data)==digest
    return sha1(b'blob '+str(size).encode()+b'\0'+data).hexdigest()==digest


def prepare(root, raw, card):
    records=catalog(raw)
    data=plan(records)
    require(len(data)==1092,'Incorrect split')
    _,oid,n,_=next(x for x in records if x[0]=='README.md')
    require(verify(card,n,oid),'Source card mismatch')
    store(root/'README.md',card)
    store(root/'files.json',encode(records))
    print('fixed validation',len(data),'cross-split files excluded',1134-len(data))


def fetch(root, *, workers=5):
    import httpx
    batch=load(root)
    stop=Event()
    done=failed=0
    jobs=[(v['f'],root/'images'/(v['sha']+'.jpg'),v['n'],v['sha']) for v in batch]
    jobs+=[(v['label'],root/'labels'/(v['sha']+'.txt'),v['size'],v['oid']) for v in batch]
    with httpx.Client(timeout=35,follow_redirects=True) as client:
        def get(job):
            name,path,n,digest=job
            if path.exists() and verify(path.read_bytes(),n,digest):
                return True
            if not n:
                require(verify(b'',n,digest),'Missing upstream label')
                store(path,b'',mutable=True)
                return True
            for i in range(4):
                if stop.is_set():
                    return False
                try:
                    with client.stream('GET',URL+quote(name,safe='/')) as res:
                        if res.status_code in (401,403,429):
                            stop.set()
                            print('Source paused',res.status_code,flush=True)
                            return False
                        res.raise_for_status()
                        data=bytearray()
                        for chunk in res.iter_bytes():
                            data.extend(chunk)
                            if len(data)>n:
                                break
                    if verify(bytes(data),n,digest):
                        store(path,data,mutable=True)
                        return True
                except httpx.HTTPError:
                    pass
                if stop.wait(2**i):
                    break
            return False

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for future in as_completed([pool.submit(get,j) for j in jobs]):
                if future.result():
                    done+=1
                else:
                    failed+=1
                if (done+failed)%20==0 or done+failed==len(jobs):
                    state=dict(verified=done,failed=failed,total=len(jobs),updated=int(time.time()))
                    store(root/'transfer.json',encode(state),mutable=True)
                if failed>=12:
                    stop.set()
    print('verified',done,'missing',failed)
    require(done==len(jobs),'Archive incomplete. Rerun to resume.')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('--catalog',type=Path)
    parser.add_argument('--card',type=Path)
    parser.add_argument('--workers',type=int,choices=range(1,9),default=5)
    args=parser.parse_args()
    if args.catalog:
        prepare(args.root,args.catalog.read_bytes(),args.card.read_bytes())
    fetch(args.root,workers=args.workers)
