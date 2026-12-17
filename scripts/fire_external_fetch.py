"""Fetch bounded, verified HTTP byte ranges of a pinned public video dataset."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import re
import threading
import time
import zipfile

REVISION = '1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79'
URL = ('https://huggingface.co/datasets/pyronear/wildfires2025/resolve/'+REVISION+
       '/videos/pyronear2025.zip')
SIZE, DIRECTORY = 9309000338, 9282484093
CENTRAL_SHA = '193e30619657c87dfd8b812c2ef6fd983d9ae60c88c5f6a3f1e12d43b423fc20'
CAP = 1_850_000_000
FRENCH = re.compile(r'(sdis-07|sdis-77|force-06)_([a-z0-9-]+)_(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)')
LOCK = threading.Lock()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    if not isinstance(data, bytes):
        data = json.dumps(data,sort_keys=True,allow_nan=False,separators=(',',':')).encode()
    tmp = path.with_suffix('.part')
    with tmp.open('wb') as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)


def request(root, start, end):
    import requests
    if not 0 <= start < end <= SIZE or end-start > 28_000_000:
        raise ValueError('Invalid byte range')
    budget = root/'budget.json'
    for attempt in range(3):
        with LOCK:
            total = json.loads(budget.read_bytes()) if budget.exists() else SIZE-DIRECTORY
            if total + end-start > CAP:
                raise RuntimeError('Stop before transfer budget')
            save(budget,total+end-start)
        try:
            with requests.get(URL,headers={'Range':f'bytes={start}-{end-1}',
                    'Accept-Encoding':'identity'},stream=True,timeout=(12,50)) as res:
                if res.status_code in (500,502,503,504):
                    raise requests.ConnectionError()
                if (res.status_code != 206 or not res.url.startswith('https://') or
                        res.headers.get('Content-Range') != f'bytes {start}-{end-1}/{SIZE}'):
                    raise ValueError('Range request refused or inconsistent, HTTP '+str(res.status_code))
                data = res.raw.read(end-start)
                if len(data) != end-start:
                    raise requests.ConnectionError()
                return data
        except (requests.RequestException, OSError):
            time.sleep(2**attempt)
    raise RuntimeError('Public archive transfer unavailable, resume later')


class Segment(io.RawIOBase):
    """Expose only the requested bytes of a ZIP64 archive, never materialize holes."""
    def __init__(self, start, data):
        self.start, self.data, self.pos = start, data, start

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = (0,self.pos,SIZE)[whence]+offset
        return self.pos

    def seekable(self):
        return True

    def read(self, n=-1):
        end = SIZE if n < 0 else min(SIZE,self.pos+n)
        if not self.start <= self.pos <= end <= self.start+len(self.data):
            raise ValueError('Archive member outside fetched interval')
        old, self.pos = self.pos, end
        return self.data[old-self.start:end-self.start]


def archive(root):
    central = root/'archive-central.zip.tail'
    if not central.exists():
        save(central,request(root,DIRECTORY,SIZE))
    raw = central.read_bytes()
    if sha(raw)!=CENTRAL_SHA:
        raise ValueError('Unexpected archive directory')
    return zipfile.ZipFile(Segment(DIRECTORY,raw))


def select(zf, extension):
    selected = {}
    for item in zf.infolist():
        path = Path(item.filename)
        if path.suffix != extension or not FRENCH.fullmatch(path.stem):
            continue
        if (path.parts[:2] != ('pyronear2025','data') or path.parts[2] not in ('test','train','val')
                or path.parts[3] != path.stem.split('_')[1]
                or (extension=='.txt' and path.parts[4:]!=('labels',path.name))
                or (extension=='.jpg' and len(path.parts)!=5)):
            raise ValueError('Unexpected group or filename')
        limit = 32_768 if extension=='.txt' else 4_000_000
        if (path.stem in selected or item.file_size>limit or item.compress_size>limit
                or item.compress_type not in (0,8) or item.flag_bits & 1):
            raise ValueError('Invalid member')
        selected[path.stem]=item
    return selected


def fetch(root,zf,items,extension):
    directory = root/('labels' if extension=='.txt' else 'frames')
    directory.mkdir(exist_ok=True)
    pending = []
    for stem, item in sorted(items.items(),key=lambda pair:pair[1].header_offset):
        if not FRENCH.fullmatch(stem) or Path(item.filename).name != stem+extension:
            raise ValueError('Unknown member name')
        path = directory/(stem+extension)
        if path.exists():
            if (path.stat().st_size!=item.file_size
                    or zipfile.crc32(path.read_bytes())!=item.CRC):
                raise ValueError('Cache mismatch, isolate corrupt file and retry')
            continue
        start = item.header_offset
        end = min(DIRECTORY,start+item.compress_size+384)
        if pending and start<=pending[-1][1]+512 and end-pending[-1][0] < 4_000_000:
            pending[-1][1]=max(pending[-1][1],end)
            pending[-1][2].append((item,path))
        else:
            pending.append([start,end,[(item,path)]])
    def work(region):
        start,end,targets = region
        data = request(root,start,end)
        with LOCK:
            zf.fp = Segment(start,data)
            for item,path in targets:
                content = zf.read(item)
                if len(content)!=item.file_size:
                    raise ValueError('Short archive member')
                save(path,content)
    def status(complete):
        save(directory/'status.json',dict(remaining_batches=len(pending),complete=complete))
    status(False)
    with ThreadPoolExecutor(max_workers=3) as pool:
        while pending:
            list(pool.map(work,pending[:6]))
            del pending[:6]
            status(not pending)
    status(True)


if __name__=='__main__':
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    root=parser.parse_args().directory
    root.mkdir(parents=True,exist_ok=True)
    with (root/'fetch.lock').open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with archive(root) as zf:
            fetch(root,zf,select(zf,'.txt'),'.txt')
