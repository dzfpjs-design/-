"""Offline review of exact identity only, with no inferred labels or interpolation."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import tarfile

import cv2
import numpy as np

from scripts.fire_first_truth import ORIGINAL,TRUTH,verified
from scripts.fire_fresh_source import read,require,freeze,sha


AIM = {'AIM-1.0.tar.gz':'cc31ec93cca660c56ca84bd335baa95819c0dd227840cdcae3d4891189b5d62a',
       'AIM-2.0.tar.gz':'fe28a29e43ad95ae500588ce42e3717658a52abebf775615f7b8588f0c0b6485'}
OFFICIAL = {'CSV.html':'e367cbd9a598708a8b0138d1b00dfd86a5367a6c3530435606f020ea49325409',
            'VOC.html':'403f1225ed96452c293a03243bff4a7d842485f1e570f4c35e4c7fa4aa96ff28'}


def checksum(path):
    import hashlib
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def anonymous(path,signatures):
    require(checksum(path)==AIM[path.name],'Archive changed')
    ids,images,exact=set(),set(),[]
    # Read only ordinary JPEG and XML members of a pinned archive. No extraction to disk.
    with tarfile.open(path,'r|gz') as stream:
        for item in stream:
            name=Path(item.name)
            if not item.isfile() or name.name.startswith('._') or name.suffix not in {'.jpeg','.xml'}:
                continue
            require(0<item.size<4_000_000,'Outsize entry')
            b=stream.extractfile(item).read()
            if name.suffix=='.xml':
                require(not re.search(rb'\b1[45-7][0-9]{8}\b',b),'Review original timestamps')
                ids.add(name.stem)
            else:
                images.add(name.stem)
                if sha(b) in signatures:
                    exact.append(dict(id=name.stem,original=signatures[sha(b)]))
    require(ids==images,'Unpaired anonymous annotation')
    return dict(count=len(ids),exact=exact,sha256=AIM[path.name])


def versions(src):
    # Identity checks only. A similar picture from the same view is not a match.
    yield sha(src)
    frame=cv2.imdecode(np.frombuffer(src,np.uint8),cv2.IMREAD_COLOR)
    for interpolation in (cv2.INTER_LINEAR,cv2.INTER_LINEAR_EXACT,cv2.INTER_AREA,cv2.INTER_CUBIC):
        small=cv2.resize(frame,(640,480),interpolation=interpolation)
        for quality in (75,95):
            ok,compressed=cv2.imencode('.jpg',small,[cv2.IMWRITE_JPEG_QUALITY,quality])
            require(ok,'Could not reconstruct JPEG')
            yield sha(compressed.tobytes())


def audit(root,work):
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)
    source=root/'新增序列'/'hpwren'
    verified(source/'inputs.json',ORIGINAL)
    verified(source/'truth'/'labels.json',TRUTH)
    inputs=read(source/'inputs.json')
    truth=read(source/'truth'/'labels.json')
    first=[]
    for row,gt in zip(inputs,truth,strict=True):
        require(row['digest']==gt['digest'],'Clock and label source mismatch')
        if 0<=gt['t']<=60:
            first.append((row,gt))
    groups={r['group'] for r,t in first}
    paper=root/'盲测'/'ustc-labels'
    splits={s:sum(g in (paper/(s+'.txt')).read_text().split() for g in groups)
            for s in ('train','validation','test')}
    html={k:verified(work/k,v).decode() for k,v in OFFICIAL.items()}
    official={k:sum(g in text for g in groups) for k,text in html.items()}
    metadata=read(root/'样本库'/'labels'/'all_boxes.json')
    collector=Counter()
    released={Path(r['path']).stem for f in work.glob('pyro-*.json') for r in read(f)
              if Path(r['path']).stem.startswith('hpwren_figlib_')}
    require(len(released)==1991,'Incomplete Pyro25 listing')
    signatures={}
    rows=[]
    for row,gt in first:
        group=row['group']
        item=next(t for t in read(source/'truth'/group/'images.json') if t['stamp']==row['stamp'])
        key=f"{group}/{row['stamp']}_{gt['t']:+06d}"
        status=gt['box_status']
        collector[status]+=1
        rows.append(dict(digest=row['digest'],status=status,manual=key in metadata,
                         image_collection=Path(item['path']).stem in released))
        if status=='missing_annotation':
            for digest in versions(verified(source/row['file'],row['digest'])):
                signatures[digest]=row['digest']
    aim={k:anonymous(work/k,signatures) for k in AIM}
    report=dict(inputs=ORIGINAL,annotations=TRUTH,first=len(first),status=dict(collector),
                official=official,splits=splits,supplement_sources=rows,anonymous=aim)
    freeze(work/'audit.json',report)
    print('groups',splits,'HPWREN',official,'archived JPEG exact matches',
          {k:len(d['exact']) for k,d in aim.items()})


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    audit(**vars(parser.parse_args()))
