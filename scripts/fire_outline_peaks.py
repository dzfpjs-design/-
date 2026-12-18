"""Replay the frozen motion peak on development data, without training or reading annotations."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import os
from pathlib import Path

from scripts import fire_motion_frames as clips
from scripts.fire_onset import require, read

HOME = '首烟轮廓'
DEV = ('train','valid','ridge')
SELECTED = '7b3a2135946eb6ceb12a8feded9d0fd3b0383070a685f5d31afafcf9051b4398'
seal = clips.maps.seal
sha = clips.source.file_sha


def rebuild(src, seq, index):
    decoded = {}
    out = []
    for i, row in enumerate(seq):
        key = row['digest']
        entry = index[key]
        decoded[i] = clips.source.image(src, row)
        decoded.pop(i-clips.N, None)
        # A block starts with up to five context images from the previous
        # block. They have a valid peak there, but are only references here.
        if i < clips.N-1 or entry['state'] != 'ok':
            continue
        history = clips.sequence(seq, i)
        require([seq[j]['digest'] for j in history[:-1]] == entry['refs'], 'Motion history changed')
        value = clips.encode([decoded[j] for j in history])
        require(value is not None and clips.maps.digest(value.tobytes()) == entry['sha'],
                'Different motion input')
        out.append((key,value))
    return out


def prepare(root, device, workers):
    from scripts import fire_motion_train as fit
    import torch

    clips.init()
    torch.set_num_threads(2)
    out = root/HOME/'peaks'
    read(root/clips.HOME/'fit/selected.json', SELECTED)
    model, cutoff = fit.load(root, device)
    with ThreadPoolExecutor(workers) as pool:
        for part in DEV:
            source, rows = clips.dataset(root,part)
            orig, entries = clips.read(root,part)
            require(rows == orig, 'Divergent input')
            index = {e['key']:e for e in entries}
            dest = out/part
            plan = seal(dest/'plan.json',dict(part=part,selected=SELECTED,cutoff=cutoff,device=device,
                        torch=str(torch.__version__),code=sha(Path(__file__)),
                        source=sha(root/clips.HOME/part/'index.json')))
            jobs = []
            for seq in clips.source.partition(rows):
                for pos in range(0,len(seq),36):
                    data = seq[max(0,pos+1-clips.N):pos+36]
                    path = dest/(seq[pos]['digest']+'.json')
                    if path.exists():
                        jobs.append((path,None))
                    elif part == 'train':
                        jobs.append((path,pool.submit(rebuild,source,data,index)))
                    else:
                        batch = [index[x['digest']] for x in seq[pos:pos+36]]
                        def cached(values):
                            return [(a['key'],clips.load(root/clips.HOME/part,a))
                                    for a in values if a['state']=='ok']
                        jobs.append((path,pool.submit(cached,batch)))
            rows_out = []
            for n in range(len(jobs)):
                path, future = jobs[n]
                if future is not None:
                    pairs = future.result()
                    scores = fit.predict(model,[x for _,x in pairs],device)
                    seal(path,dict(plan=plan,records=[dict(key=k,**v)
                          for (k,_),v in zip(pairs,scores,strict=True)]))
                    jobs[n] = None
                saved = read(path)
                require(saved['plan']==plan,'Changed peak block')
                rows_out.extend(saved['records'])
                if n%10==0:
                    print(part,n+1,len(jobs),len(rows_out),flush=True)
            require([r['key'] for r in rows_out]==[e['key'] for e in entries if e['state']=='ok'],
                    'Incomplete peaks')
            print(part,len(rows_out),seal(out/(part+'.json'),dict(plan=plan,rows=rows_out)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument('root',type=Path)
    args.add_argument('--device',choices=['cpu','mps'],default='cpu')
    args.add_argument('--workers',type=int,default=6)
    opt=args.parse_args()
    prepare(opt.root.resolve(),opt.device,opt.workers)
