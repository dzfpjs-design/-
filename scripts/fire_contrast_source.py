"""Pinned Pyro-SDIS v2 metadata first. No credentials or remote executable content."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import io
import json
from pathlib import Path
import threading
import time

from scripts.fire_external_fetch import save, sha

REVISION='ebfc02d0cba7f7dfe0623d13bcf0f0aa8a38e3ee'
URL='https://huggingface.co/datasets/pyronear/pyro-sdis/resolve/'+REVISION+'/data/'
SHARDS={'train-00000-of-00003':366066784,'train-00001-of-00003':349068852,
        'train-00002-of-00003':481398764,'val-00000-of-00001':121991632}
LIMIT=450_000_000
LOCK=threading.Lock()
COLUMNS=['annotations','image_name','partner','camera','date']


def piece(root,key,start,end):
    import requests
    import urllib3
    if not 0<=start<end<=SHARDS[key] or end-start>25_000_000:
        raise ValueError('Invalid parquet interval')
    store=root/'pieces'
    store.mkdir(exist_ok=True)
    cache=store/f'{key}.{start}-{end}.bin'
    check=cache.with_suffix('.sha256')
    if cache.exists() and check.exists():
        raw=cache.read_bytes()
        if len(raw)!=end-start or check.read_text()!=sha(raw):
            raise ValueError('Corrupt range, isolate and retry')
        return raw
    for attempt in range(3):
        with LOCK:
            budget=root/'budget.json'
            spent=json.loads(budget.read_bytes()) if budget.exists() else 0
            if spent+end-start>LIMIT:
                raise RuntimeError('Stop before reaching the byte cap')
            save(budget,spent+end-start)
        try:
            with requests.get(URL+key+'.parquet',headers={'Range':f'bytes={start}-{end-1}',
                    'Accept-Encoding':'identity'},stream=True,timeout=(12,40)) as res:
                if res.status_code in (500,502,503,504):
                    raise requests.ConnectionError()
                if (not res.url.startswith('https://') or res.status_code!=206
                    or res.headers.get('Content-Range')!=f'bytes {start}-{end-1}/{SHARDS[key]}'):
                    raise ValueError('Range not supplied, HTTP '+str(res.status_code))
                raw=res.raw.read(end-start)
                if len(raw)!=end-start:
                    raise requests.ConnectionError()
        except (requests.RequestException,urllib3.exceptions.HTTPError,OSError):
            time.sleep(2**attempt)
            continue
        save(cache,raw)
        save(check,sha(raw).encode())
        return raw
    raise RuntimeError('Unable to read range. Resume from cache later.')


class Sparse(io.RawIOBase):
    def __init__(self, key, tail):
        self.size=SHARDS[key]
        self.pos=0
        self.fields=[(self.size-len(tail),tail),(0,b'PAR1')]

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos=(0,self.pos,self.size)[whence]+offset
        return self.pos

    def read(self,n=-1):
        last=self.size if n<0 else min(self.size,self.pos+n)
        for start,data in self.fields:
            if start<=self.pos<=last<=start+len(data):
                old,self.pos=self.pos,last
                return data[old-start:last-start]
        raise ValueError('Not in selected fields')


def shard(root,key):
    import pyarrow.parquet as pq
    size=SHARDS[key]
    source=Sparse(key,piece(root,key,size-65536,size))
    file=pq.ParquetFile(source,pre_buffer=False)
    if file.schema.names!=['bytes','path',*COLUMNS]:
        raise ValueError('Unexpected schema')
    return file,source


def bounds(metadata,i,images=False):
    group=metadata.row_group(i)
    if not 1<=group.num_rows<=100:
        raise ValueError('Unbounded row group')
    start=group.column(0 if images else 2)
    last=group.column(1 if images else 6)
    return (start.dictionary_page_offset or start.data_page_offset,
            (last.dictionary_page_offset or last.data_page_offset)+last.total_compressed_size)


def collect(root):
    records=[]
    for key in SHARDS:
        file,source=shard(root,key)
        groups=range(file.num_row_groups)
        def get(i):
            low,high=bounds(file.metadata,i)
            return low,piece(root,key,low,high)
        with ThreadPoolExecutor(max_workers=3) as threads:
            source.fields.extend(threads.map(get,groups))
        for i in groups:
            rows=file.read_row_group(i,columns=COLUMNS,use_threads=False).to_pylist()
            for j,r in enumerate(rows):
                annotation=r.pop('annotations')
                if not isinstance(annotation,str):
                    raise ValueError('Unknown label state')
                r.update(shard=key,part=i,row=j,blank=not annotation.strip())
                records.append(r)
        save(root/'metadata.status.json',dict(rows=len(records),shard=key))
    if (len(records)!=12378 or len({r['image_name'] for r in records})!=12378
            or sum(r['blank'] for r in records)!=1634):
        raise ValueError('Official Pyro-SDIS v2 no-smoke counts do not reconcile')
    save(root/'metadata.json',records)
    return records


def images(root,key,i):
    file,source=shard(root,key)
    low,high=bounds(file.metadata,i,True)
    source.fields.append((low,piece(root,key,low,high)))
    return file.read_row_group(i,columns=['image'],use_threads=False).column(0).to_pylist()


if __name__=='__main__':
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('output',type=Path)
    out=parser.parse_args().output
    out.mkdir(parents=True,exist_ok=True)
    with (out/'read.lock').open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        collect(out)
