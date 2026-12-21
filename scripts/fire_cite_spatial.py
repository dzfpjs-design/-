"""Retrospective spatial checks at the actual clear and first-visible frames, not onset relabeling."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import sys
from zipfile import crc32

from scripts import fire_cite_score as score, fire_external_fetch as source
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

SUMMARY='aae757b899de1f4b643e8bfecc09277c5f4a3967170788e825d463812b1097a2'
INDEX='98463769127011b0cb6b999dcf6a401174246ea131982f6438896b7bcf07e3d8'
ARMS=('yolo11n','yolov8s','temporal','smokeynet')


def paired(folder):
    review=verified_json(folder/'comparison.json',SUMMARY)
    check(review['predictions']==INDEX and not review['acceptance'] and not review['field_evidence'],
          'Expected retrospective archive')
    entries,images,_=score.validate_sources(folder)
    selected={}
    for r in review['records']:
        h=r['human']
        if (not r['retained'] or r['role']!='onset' or h['interval_seconds']>60 or r['prior_group_in_range']
                or not all(t['evaluated_at_L'] and t['evaluated_at_R'] for t in r['methods'].values())):
            continue
        key=r['key']
        frames=entries[key]['frames']
        times=[f['epoch'] for f in frames]
        check([t for t in times if h['R']<=t<=h['L']+60]==[h['R']], 'Another frame falls within deadline')
        for side in ('L','R'):
            i=times.index(h[side])
            img=images[key]['frames'][i]
            label=Path(frames[i]['frame']).with_suffix('.txt')
            member='pyronear2025/data/'+str(label.parent/'labels'/label.name)
            check(member not in selected,'Duplicate label')
            selected[member]=dict(key=key,side=side,index=i,image=img,record=r)
    check(len(selected)==118,'Changed matched sample')
    return selected


def acquire(folder,out):
    out.mkdir(mode=0o700,exist_ok=True)
    check(not out.is_symlink() and not out.stat().st_mode&0o077,'Require private directory')
    targets=paired(folder)
    with source.archive(folder) as z:
        names=[m for m in z.infolist() if m.filename in targets]
    check(len(names)==len({m.filename for m in names})==98,'Changed annotation roster')
    def fetch(m):
        check(0<m.file_size<32768 and 0<m.compress_size<32768 and m.compress_type in (0,8)
              and not m.flag_bits&1,'Unexpected label size or storage')
        name=digest(m.filename.encode())+'.txt'
        f=out/name
        check(not f.is_symlink(),'Invalid annotation path')
        if not f.is_file():
            lo=m.header_offset
            data=source.request(folder,lo,lo+m.compress_size+512)
            with source.archive(folder) as z:
                previous=z.fp
                try:
                    z.fp=source.Segment(lo,data)
                    source.save(f,z.read(m))
                finally:
                    z.fp=previous
        raw=f.read_bytes()
        check(len(raw)==m.file_size and crc32(raw)==m.CRC,'Corrupt annotation')
        return m.filename,dict(file=name,sha256=digest(raw))
    with ThreadPoolExecutor(4) as pool:
        entries=dict(pool.map(fetch,names))
    publish(out/'annotations.json',dict(entries=entries,summary=SUMMARY,archive=source.CENTRAL_SHA,
                                       acceptance=False,field_evidence=False))
    print(digest((out/'annotations.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    acquire(Path(sys.argv[1]),Path(sys.argv[2]))
