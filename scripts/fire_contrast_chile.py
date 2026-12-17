"""Gupo archive hard cases in provider-designated _fp folders. No frame-level truth."""
import argparse
from collections import defaultdict
from datetime import datetime
from itertools import product
from pathlib import Path
import json
import zipfile

from scripts import fire_external_fetch as upstream
from scripts.fire_external_fetch import save, sha


def choose(times):
    choices=[]
    for t in times:
        gaps=[int((t-prior).total_seconds()) for prior in times]
        windows=[[dt for dt in gaps if abs(dt-m)<=45] for m in (300,600,900)]
        for a,b in product(*windows[:2]):
            if not 255<=b-a<=345:
                continue
            c=min(windows[2],key=lambda dt:abs(dt-900),default=None)
            offsets=[a,b]+([c] if c else [])
            rank=(not c,sum(abs(dt-(i+1)*300) for i,dt in enumerate(offsets)),t)
            choices.append((rank,t,offsets))
    return min(choices,default=None)


def select(file):
    groups=defaultdict(dict)
    for item in file.infolist():
        path=Path(item.filename)
        if (len(path.parts)!=6 or path.parts[:2]!=('pyronear2025','data')
                or not path.parts[3].startswith('gupo-') or path.suffix!='.jpg'
                or not path.parent.name.endswith('_fp')):
            continue
        if item.file_size>4_000_000 or item.compress_size>4_000_000:
            raise ValueError('Unexpected member size')
        when=datetime.fromisoformat(path.stem)
        groups[path.parent,when.date()][when]=item
    days=defaultdict(list)
    for (case,date),records in groups.items():
        pick=choose(sorted(records))
        if not pick:
            continue
        rank,stamp,deltas=pick
        frames={int((stamp-t).total_seconds()):v for t,v in records.items()}
        days[str(date)].append((rank,str(case),[frames[d] for d in [0,*deltas]]))
    return {day:min(options,key=lambda entry:entry[:2]) for day,options in sorted(days.items())}


def frame(root,archive,item):
    from generic_agents.smoke_fixed_view import camera_view
    import cv2
    import numpy as np
    path=Path(item.filename)
    stamp=datetime.fromisoformat(path.stem)
    name='gupo/'+sha(item.filename.encode())+'.jpg'
    dst=root/name
    if not dst.exists():
        start=item.header_offset
        raw=upstream.request(root,start,start+item.compress_size+384)
        archive.fp=upstream.Segment(start,raw)
        save(dst,archive.read(item))
    raw=dst.read_bytes()
    if len(raw)!=item.file_size or zipfile.crc32(raw)!=item.CRC:
        raise ValueError('CRC mismatch')
    pixels=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if pixels is None:
        raise ValueError('Image unavailable')
    return dict(file=name,sha256=sha(raw),source_time=path.stem,
        time_basis='source_wall_clock_unknown_offset',timezone=None,
        timestamp=int((stamp-datetime(1970,1,1)).total_seconds()),
        member=item.filename,truth=None), camera_view(None,pixels)


def run(root,external):
    from generic_agents.smoke_fixed_view import same_background
    upstream.CAP=450_000_000
    tail=(external/'archive-central.zip.tail').read_bytes()
    if sha(tail)!=upstream.CENTRAL_SHA:
        raise ValueError('Archive index changed')
    (root/'gupo').mkdir(exist_ok=True)
    others=json.loads((root/'manifest.json').read_bytes())
    positive=json.loads((external/'inputs.json').read_bytes())
    seen={r['sha256'] for r in others}
    seen.update(f['sha256'] for r in positive for f in [r,*r['history']])
    results=[]
    with zipfile.ZipFile(upstream.Segment(upstream.DIRECTORY,tail)) as zf:
        for day,(_,case,items) in select(zf).items():
            (target,scene),*past=[frame(root,zf,item) for item in items]
            labels=[target,*[r for r,_ in past]]
            if len({row['sha256'] for row in labels}-seen)!=len(labels):
                raise ValueError('Overlapping image')
            seen.update(row['sha256'] for row in labels)
            view=Path(case).parts[3]
            refs=[dict(h,dt=target['timestamp']-h['timestamp'],
                same_background=bool(same_background(scene,prior))) for h,prior in past]
            results.append(dict(target,origin='pyronear/wildfires2025',revision=upstream.REVISION,
                published_split=Path(case).parts[2],source_date=day,site='gupo',view=view,
                group=Path(case).name,label_basis='published_fp_directory_only',
                history=refs,same_background=all(r['same_background'] for r in refs)))
    save(root/'gupo.json',results)


if __name__=='__main__':
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('external',type=Path)
    args=parser.parse_args()
    with (args.directory/'read.lock').open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(args.directory,args.external)
