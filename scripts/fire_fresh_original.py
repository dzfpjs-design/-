"""Match the released clips to FIgLib's camera clocks, then verify original pixels."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
import argparse
import os
import threading
import time

import numpy as np
from PIL import Image
from scripts.fire_fresh_source import BASE, read, freeze, require, hf, sha, save, catalog


class Budget:
    """Persist reservations before response bodies, also on interrupted transfers."""
    def __init__(self,work):
        self.lock=threading.Lock()
        self.path=work/'raw-budget.json'
        self.n=read(self.path) if self.path.exists() else 0
        # Reserve 20 MB for catalog HTML, headers and label retries.
        self.cap=1_480_000_000-read(work/'budget.json')
        self.next=0.

    def throttle(self):
        with self.lock:
            time.sleep(max(0,self.next-time.monotonic()))
            self.next=time.monotonic()+.37

    def reserve(self,n):
        with self.lock:
            require(0<n<=5_000_000 and self.n+n<=self.cap,'Byte limit')
            self.n+=n
            save(self.path,self.n)


def original(row,dest,budget):
    import requests
    if dest.is_file():
        return dest.read_bytes()
    for i in range(2):
        try:
            budget.throttle()
            url=BASE+row['group']+'/'+row['href']
            with requests.get(url,stream=True,timeout=(6,18),allow_redirects=False,
                              headers={'Accept-Encoding':'identity'}) as res:
                res.raise_for_status()
                require(res.status_code==200 and res.headers.get('Content-Encoding','identity')=='identity',
                        'Unexpected response')
                length=int(res.headers.get('Content-Length','0'))
                budget.reserve(length)
                raw=res.raw.read(length)
                require(len(raw)==length,'Short JPEG')
                with Image.open(BytesIO(raw)) as im:
                    require(im.format=='JPEG' and 200000<=im.width*im.height<=16000000,'Invalid frame')
                    im.load()
                hf.save(dest,raw)
                return raw
        except (OSError,requests.RequestException):
            if i:
                raise
            time.sleep(1.5)


def tasks(work):
    private=work/'truth'
    rows=[]
    for group in read(private/'groups.json'):
        folder=private/group
        if not (folder/'index.html').is_file():
            continue
        seq=catalog((folder/'index.html').read_text())
        for t,r in sorted(seq.items()):
            if -970<=t<=610:
                rows.append(dict(group=group,t=t,**r))
    return rows


def compare(raw,other):
    with Image.open(BytesIO(raw)) as im:
        a=np.asarray(im.convert('RGB').resize((320,240)),dtype=np.float32)
        size=list(im.size)
    with Image.open(BytesIO(other)) as im:
        b=np.asarray(im.convert('RGB').resize((320,240)),dtype=np.float32)
        require(abs(size[0]/size[1]-im.width/im.height)<.005,'Archive aspect ratio mismatch')
    return size,round(float(np.mean(np.abs(a-b))),5)


def collect(work):
    private=work/'truth'
    budget=Budget(private)
    store=work/'originals'
    store.mkdir(exist_ok=True)
    def fetch(r):
        path=store/(sha((r['group']+'/'+r['name']).encode())+'.jpg')
        try:
            raw=original(r,path,budget)
            return dict(group=r['group'],stamp=r['stamp'],path=path.name,digest=sha(raw),bytes=len(raw))
        except Exception as exc:
            return dict(group=r['group'],stamp=r['stamp'],error=type(exc).__name__+': '+str(exc)[:90])
    records=tasks(work)
    # Start with a clock/geometry check on a frame from each camera.
    order=sorted(records,key=lambda r:(abs(r['t']),r['group']))
    results=[]
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures=[pool.submit(fetch,r) for r in order]
        for f in as_completed(futures):
            results.append(f.result())
            if len(results)%20==0 or len(results)==len(records):
                save(private/'raw-progress.json',results)
                failures=sum('error' in x for x in results)
                print(len(results),len(records),failures,budget.n,flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work',type=Path)
    collect(**vars(parser.parse_args()))
