"""Collect distinct causal candidate peaks. No label fields are passed into scan."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path

import cv2
import numpy as np
import torch
from torch.nn.functional import max_pool2d

from scripts import fire_plume_inputs as data, fire_plume_model as model
from scripts.fire_fine_data import manifest
from scripts.fire_onset import read, require, fingerprint, lock, serialize
from scripts.fire_plume_policy import INPUTS
from scripts.fire_plume_predict import images_only
from scripts.fire_plume_train import frozen

COUNT = 6
PARTS = ("train","valid","timeline","fresh","watch","extra","clear")
CLEAR = "6e279f8fbb1541066cf05d38b78481e8bfe094ad219f1b758efea2fcbf3f955d"
EXTRA = "c4c1a92c5a75c804896a6859565e2219aa5e08cd41a54d0ba0917a8c767d8a1a"
WATCH = "5310c37c99875d0875478797ff27e0fc5f7f1f0473a369c7e48151306e78ff1f"


def source(root, part):
    if part=="clear":
        folder=root/"连续值守对照/20261204"
        return folder, read(folder/"inputs.json",CLEAR)
    if part=="watch":
        folder=root/"连续值守对照"
        return folder, read(folder/"inputs.json",WATCH)
    if part=="extra":
        folder=root/"首分钟补标/extra"
        return folder, read(folder/"inputs.json",EXTRA)
    if part=="fresh":
        folder=root/"新增序列/hpwren"
        return folder, read(folder/"inputs.json",INPUTS)
    require(part in PARTS,"Unknown image set")
    return root/"样本库", manifest(root/"烟羽专用训练/history",part)


def pin(records):
    return fingerprint(serialize(records))


def key(seq):
    return fingerprint(seq[0]["group"].encode())[:24]


def peaks(output):
    require(output.ndim==4 and output.shape[1]==5,"Invalid network shape")
    heat = output[:,:1].contiguous().cpu()
    # Competition over a roughly 36-pixel neighbourhood suppresses near-duplicates.
    mask = heat==max_pool2d(heat,9,1,4)
    idx = heat.masked_fill(~mask,-torch.inf).flatten(1).topk(COUNT,dim=1).indices
    records = output.cpu().flatten(2).transpose(1,2)
    h,w = heat.shape[2:]
    selected = records.gather(1,idx[...,None].expand(-1,-1,5))
    result = []
    for indices, values,flags in zip(idx.tolist(),selected.tolist(),
                                    mask.flatten(1).gather(1,idx).tolist()):
        items = []
        for i,(score,dx,dy,lw,lh),flag in zip(indices,values,flags):
            require(all(map(math.isfinite,(score,dx,dy,lw,lh))), "Non-finite location")
            if not flag:
                continue
            bw,bh = [model.ANCHOR*math.exp(min(4,max(-3,v))) for v in (lw,lh)]
            x,y = i%w+.5+dx*bw, i//w+.5+dy*bh
            box=[max(0.,(x-.5*bw)/w),max(0.,(y-.5*bh)/h),
                 min(1.,(x+.5*bw)/w),min(1.,(y+.5*bh)/h)]
            if box[2]>box[0] and box[3]>box[1]:
                items.append(dict(score=score,box=box))
        require(items,"No valid spatial candidate")
        result.append(items)
    return result


def frames(src, seq):
    cache, images, results = {}, [], []
    for n,row in enumerate(seq):
        state = "history"
        refs = data.prior(seq,n)
        if refs:
            for j in (n,*refs):
                if j not in cache:
                    cache[j] = data.image(src,seq[j])
            x=data.features(cache[n],[cache[j] for j in refs])
            state="registration" if x is None else "ok"
            if x is not None:
                images.append(x)
        results.append(dict(key=row["digest"],group=row["group"],stamp=row["stamp"],
                            state=state,refs=refs,peaks=[]))
        cache={j:v for j,v in cache.items() if row["stamp"]-seq[j]["stamp"]<=900}
    return results,images


def chunks(seq):
    # Include prior images for long days without retaining a day's raw pixels.
    for start in range(0,len(seq),40):
        prefix=start
        while prefix>0 and seq[start]["stamp"]-seq[prefix-1]["stamp"]<=900:
            prefix-=1
        yield prefix,start,seq[prefix:start+40]


def task(src, span):
    prefix,start,seq=span
    results,images=frames(src,seq)
    drop=start-prefix
    n=sum(r["state"]=="ok" for r in results[:drop])
    for r in results[drop:]:
        if r["refs"]:
            r["refs"]=[prefix+k for k in r["refs"]]
    return results[drop:],images[n:]


def archive(out, seq):
    file=out/(key(seq)+".json")
    entry=read(file)
    require(entry["sequence"]==pin(seq) and entry["sha"]==pin(entry["records"])
            and [i["key"] for i in entry["records"]]==[i["digest"] for i in seq],
            "Candidates do not match images")
    return entry["records"]


@torch.inference_mode()
def scan(root, dest, part, device, workers):
    src,raw=source(root,part)
    rows=images_only(raw)
    groups=data.partition(rows)
    out=dest/part/"scan"
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    directory=root/"微弱烟羽定位/dense"
    spec=frozen(directory)
    lock(out/"plan.json",dict(weights=spec["sha"],source=pin(rows),part=part,device=device,
         torch=str(torch.__version__),code=data.file_sha(Path(__file__)),
         features=data.file_sha(Path(data.__file__)),model=data.file_sha(Path(model.__file__))))
    net=model.Head().to(device)
    net.load_state_dict(torch.load(directory/spec["weights"],map_location="cpu",weights_only=True))
    net.eval()
    cv2.setNumThreads(1)
    chunks_to_do=[(seq,chunk) for seq in groups if not (out/(key(seq)+".json")).exists()
                  for chunk in chunks(seq)]
    with ThreadPoolExecutor(workers) as pool:
        jobs={}
        for i,(seq,chunk) in enumerate(chunks_to_do):
            if chunk[1]==0:
                combined=[]
            for j in range(i,min(len(chunks_to_do),i+workers)):
                if j not in jobs:
                    jobs[j]=pool.submit(task,src,chunks_to_do[j][1])
            results,images=jobs.pop(i).result()
            targets=[r for r in results if r["state"]=="ok"]
            for first in range(0,len(images),6):
                tensor=model.prepare(np.stack(images[first:first+6]),device)
                for r,locations in zip(targets[first:first+6],peaks(net(tensor)),strict=True):
                    r["peaks"]=locations
            combined.extend(results)
            if len(combined)==len(seq):
                lock(out/(key(seq)+".json"),dict(sequence=pin(seq),records=combined,sha=pin(combined)))
            if i%5==0:
                print(part,i+1,len(chunks_to_do),flush=True)
    lock(out/"index.json",{key(s):pin(archive(out,s)) for s in groups})
    print(part,"done",len(groups),len(rows),flush=True)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("dest",type=Path)
    cli.add_argument("parts",nargs="+",choices=PARTS)
    cli.add_argument("--workers",type=int,default=5,choices=range(1,9))
    cli.add_argument("--device",choices=["cpu","mps"],default="cpu")
    args=cli.parse_args()
    for part in args.parts:
        scan(args.root,args.dest,part,args.device,args.workers)
