"""Acquire the chosen public sequences using bounded, restartable HTTPS ranges."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import argparse
import os
import zipfile

from PIL import Image
from scripts.fire_fresh_source import LABEL, read, require, freeze, hf, sha, save, candidates, archive, clock


def extract(root,work):
    private=work/'truth'
    z=archive(root)
    groups=read(private/'groups.json')
    require(groups==sorted(candidates(root,z)), 'Candidate list changed')
    hf.CAP=1_340_000_000
    images=defaultdict(list)
    for item in z.infolist():
        path=Path(item.filename)
        if len(path.parts)!=5 or path.suffix!='.jpg' or path.parts[3] not in groups:
            continue
        match=LABEL.fullmatch(path.stem)
        require(match and path.parts[:2]==('pyronear2025','data')
                and path.parts[2] in ('train','test','val') and item.compress_type in (0,8)
                and not item.flag_bits&1 and max(item.file_size,item.compress_size)<4000000,
                'Invalid public image entry')
        images[path.parts[3]].append((clock(match),item))
    folder=work/'frames'
    folder.mkdir(exist_ok=True)

    def fetch(group):
        target=private/group
        target.mkdir(exist_ok=True)
        records=sorted(images[group],key=lambda r:r[0])
        path=target/'images.json'
        if path.exists():
            return [group,len(read(path))]
        bounds=[item for _,item in records]
        start=min(i.header_offset for i in bounds)
        end=max(i.header_offset+i.compress_size+384 for i in bounds)
        require(start>0 and 0<end-start<=20000000, 'Oversized block')
        try:
            block=hf.request(private,start,end)
            with hf.LOCK:
                z.fp=hf.Segment(start,block)
                files=[(stamp,item,z.read(item)) for stamp,item in records]
            rows=[]
            for stamp,item,raw in files:
                require(len(raw)==item.file_size and zipfile.crc32(raw)==item.CRC,'Bad image')
                with Image.open(BytesIO(raw)) as image:
                    require(image.format=='JPEG' and 200000<=image.width*image.height<=16000000,
                            'Unexpected JPEG dimensions')
                    image.load()
                    dim=list(image.size)
                digest=sha(raw)
                dest=folder/(digest+'.jpg')
                if dest.exists():
                    require(sha(dest.read_bytes())==digest,'Changed image')
                else:
                    hf.save(dest,raw)
                rows.append(dict(stamp=stamp,digest=digest,size=dim,path=item.filename))
            freeze(path,rows)
            return [group,len(rows)]
        except Exception as exc:
            return [group,type(exc).__name__,str(exc)[:80]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=[]
        for result in pool.map(fetch,groups):
            results.append(result)
            save(private/'archive-status.json',results)
            print(*result,flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    extract(**vars(parser.parse_args()))
