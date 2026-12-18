"""Replay the frozen two-scale motion gate on new camera-days, never on a live channel."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import os
from scripts import fire_season_cache as season
from scripts.fire_onset import lock, require, fingerprint, serialize
from scripts.fire_plume_inputs import partition, file_sha

PARTS = ('ihvy-n','chino-n','sedgwick-n','signal-n','near','coast')
HOME = '季节值守/双路复核'


def dataset(root, part):
    require(part in PARTS, 'Unplanned camera')
    folder = (root/'季节值守/固定机位').resolve()
    rows = season.read(folder,part)
    for row in rows:
        path = (folder/row['file']).resolve()
        require(path.is_relative_to(folder) and file_sha(path)==row['digest'],'Changed image')
    return folder, rows


def check(rows, output):
    from scripts import fire_lens_series as lens
    require(len(rows)==len(output),'Missing or repeated predictions')
    offset = 0
    for seq in partition(rows):
        for i,item in enumerate(seq):
            answer = output[offset]
            ids = lens.scan.data.history(seq,i)
            refs = [seq[j]['digest'] for j in ids]
            require(answer['key']==item['digest'] and refs==answer['refs'],'Wrong image or context')
            require(answer['status'] in (('unstable','ok') if refs else ('history',)), 'Unexpected registration')
            require(answer['status']=='ok' or not (answer['coarse'] or answer['fine']),'Unusable history')
            offset += 1


def replay(root, part, pool):
    from scripts import fire_lens_series as lens
    src, frames = dataset(root,part)
    dest = root/HOME/part
    dest.mkdir(mode=0o700,parents=True,exist_ok=True)
    spec = lens.specification(frames)
    lock(dest/'plan.json',spec)
    pin = fingerprint(serialize(spec))
    jobs = [(src,batch,i,dest/(batch[i]['digest']+'.json'),pin) for seq in partition(frames)
            for batch,i in lens.scan.split(seq,n=14)]
    out = []
    for j,results in enumerate(pool.map(lens.worker,jobs),1):
        out.extend(results)
        if j%10==0:
            print(part,len(out),len(frames),flush=True)
    check(frames,out)
    lens.scan.seal(dest/'observed.json',pin,out)
    print(part,len(out),file_sha(dest/'observed.json'),flush=True)


if __name__=='__main__':
    from scripts import fire_lens_series as lens
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('parts',nargs='+',choices=PARTS)
    parser.add_argument('--workers',type=int,default=6,choices=range(1,9))
    args = parser.parse_args()
    with ProcessPoolExecutor(args.workers,initializer=lens.init) as pool:
        for part in args.parts:
            replay(args.root.resolve(),part,pool)
