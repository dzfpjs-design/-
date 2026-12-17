"""Sealed, offline multi-box detector replay with full-frame and overlapping crops."""
from concurrent.futures import ProcessPoolExecutor
import argparse
from pathlib import Path

from scripts.fire_onset import lock, read, require, serialize, fingerprint
from scripts.fire_plume_inputs import file_sha
from scripts.fire_onset_rank import iou
from scripts import fire_bench
from generic_agents.smoke_detector import _box, _decode

INPUTS = "b713645a69dc64f7909fb2172980390a5826470bf27758a6be793f05a7c96754"


def dedup(items,threshold=.45):
    kept=[]
    for item in sorted(items,key=lambda r:r["score"],reverse=True):
        if not any(iou(item["box"],x["box"])>=threshold for x in kept):
            kept.append(item)
            if len(kept)==32:
                break
    return kept


def detector_outputs(detector,im,transform):
    import cv2
    import numpy as np
    h,w=im.shape[:2]
    factor=detector.size/max(h,w)
    rw,rh=round(w*factor),round(h*factor)
    left,top=(detector.size-rw)//2,(detector.size-rh)//2
    canvas=np.full((detector.size,detector.size,3),114,np.uint8)
    canvas[top:top+rh,left:left+rw]=cv2.resize(im,(rw,rh))
    tensor=np.ascontiguousarray(canvas[:,:,::-1].transpose(2,0,1)[None],dtype=np.float32)
    tensor/=255
    all_rows=detector.model.run(None,{detector.name:tensor})[0]
    require(all_rows.ndim==3 and all_rows.shape[:2]==(1,5) and all_rows.shape[2]
            and np.isfinite(all_rows).all() and all_rows[0,4].min()>=0 and all_rows[0,4].max()<=1,
            "Bad detector output")
    found=[]
    x,y,dx,dy=transform
    for cx,cy,bw,bh,confidence in all_rows[0].T[all_rows[0,4]>=.1].tolist():
        relative=((cx-bw/2-left)/rw,(cy-bh/2-top)/rh,
                  (cx+bw/2-left)/rw,(cy+bh/2-top)/rh)
        box=_box(tuple(min(1.,max(0.,v)) for v in relative))
        if box:
            a,b,c,d=box
            found.append(dict(score=confidence,box=[x+a*dx,y+b*dy,x+c*dx,y+d*dy]))
    return dedup(found)


def windows(w,h):
    # Four overlapping half-scale views. No coordinates or labels from the event.
    cw,ch=round(w*.60),round(h*.60)
    return [(x,y,cw,ch) for y in (0,h-ch) for x in (0,w-cw)]


def init():
    from generic_agents.fire_compute import load_detector
    global pair
    pair=load_detector("cpu")
    require([pair.primary.digest,pair.secondary.digest]==[fire_bench.PRIMARY,fire_bench.SECONDARY],
            "Detector pins differ")


def detect(job):
    root,item=job
    src=(root/item["file"]).resolve()
    require(src.is_relative_to(root.resolve()),"Bad image path")
    blob=src.read_bytes()
    require(fingerprint(blob)==item["digest"],"Source frame changed")
    im=_decode(blob)
    h,w=im.shape[:2]
    require([w,h]==item["size"],"Geometry mismatch")
    result={}
    for tag,det in [("primary",pair.primary),("secondary",pair.secondary)]:
        full=detector_outputs(det,im,(0.,0.,1.,1.))
        tiled=[]
        for x,y,cw,ch in windows(w,h):
            tiled.extend(detector_outputs(det,im[y:y+ch,x:x+cw],(x/w,y/h,cw/w,ch/h)))
        result[tag]=dict(full=full,zoom=dedup(tiled))
    return dict(key=item["digest"],**result)


def run(root,output,workers):
    source=read(root/"跟踪核验/inputs.json",INPUTS)
    keys=[item["digest"] for item in source]
    require(len(keys)==len(set(keys)),"Duplicate frame")
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    plan=dict(source=INPUTS,code=file_sha(Path(__file__)),weights=fire_bench._pin())
    lock(output/"plan.json",plan)
    todo=[]
    records={}
    for item in source:
        file=output/(item["digest"]+".json")
        if file.exists():
            saved=read(file)
            require(saved["row"]["key"]==item["digest"] and
                    saved["sha"]==fingerprint(serialize([plan,saved["row"]])),"Changed detection")
            records[item["digest"]]=saved["row"]
        else:
            todo.append((root,item))
    if todo:
        with ProcessPoolExecutor(max_workers=workers,initializer=init) as pool:
            for row in pool.map(detect,todo):
                lock(output/(row["key"]+".json"),dict(row=row,sha=fingerprint(serialize([plan,row]))))
                records[row["key"]]=row
                if len(records)%20==0:
                    print(len(records),len(source),flush=True)
    lock(output/"predictions.json",dict(plan=plan,values=[records[k] for k in keys]))
    print("complete",len(records))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("out",type=Path)
    cli.add_argument("--workers",type=int,choices=range(1,6),default=4)
    args=cli.parse_args()
    run(args.root,args.out,args.workers)
