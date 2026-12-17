"""Read original camera pixels at candidate sites and three registered prior times."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from scripts.fire_focus_scan import PARTS, source, archive, pin, key, images_only
from scripts import fire_plume_inputs as data
from scripts.fire_onset import read, lock, require

S = 112
C = 12
GRID = np.float32([data.W,data.H])


def region(box):
    lo,hi = np.float32(box).reshape(2,2)
    require(np.all((hi>lo)&(lo>=0)&(hi<=1)), "Invalid location")
    extent = (hi-lo)*GRID
    span = np.clip(np.sqrt(extent.prod())*5.4,55,280)/GRID
    return np.r_[(lo+hi-span)/2,(lo+hi+span)/2].tolist()


def scale(box, rect, inverse=False):
    # Camera frame <-> candidate window. Margins outside the image use reflected
    # pixels; only actual camera coordinates are allowed in the output.
    origin,corner = np.asarray(rect).reshape(2,2)
    span=corner-origin
    require((span>0).all(), "Invalid region")
    coords=np.asarray(box).reshape(2,2)
    result=(coords-origin)/span if not inverse else np.clip(coords*span+origin,0,1)
    return result.ravel().tolist()


def decode(src, row):
    f=(src/row["file"]).resolve()
    require(f.is_relative_to(src.resolve()),"Outside source")
    blob=f.read_bytes()
    require(data.raw_sha(blob)==row["digest"],"Invalid original")
    img=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    require(img is not None and list(img.shape[1::-1])==row["size"],"Unexpected frame size")
    gray=cv2.cvtColor(cv2.resize(img,(data.W,data.H),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2GRAY)
    return img,gray


def crop(img, offset, rect):
    dims=np.array(img.shape[1::-1])
    start,end=np.asarray(rect).reshape(2,2)
    width,height=(end-start)*dims/S
    x,y=(start-offset/GRID)*dims
    matrix=np.float32([[width,0,x+width*.5-.5],[0,height,y+height*.5-.5]])
    return cv2.warpAffine(img,matrix,(S,S),flags=cv2.WARP_INVERSE_MAP|cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REFLECT_101)


def channels(crops):
    now,near,mid,far=[x.astype(np.float32) for x in crops]
    def gray(x):
        return cv2.cvtColor(x,cv2.COLOR_BGR2GRAY)
    def centered(x):
        # Adjust smooth exposure drift but retain spatially local changes.
        fringe=np.concatenate([x[:7],x[-7:]],axis=0)
        return x-np.clip(fringe.mean(axis=(0,1)),-25,25)
    delta=[centered(now-ref) for ref in (near,mid,far)]
    g=[cv2.blur(gray(x),(3,3)) for x in delta]
    bg=cv2.blur(abs(g[1]-g[2]),(9,9))
    def texture(x):
        value=gray(x)
        return cv2.blur(abs(value-cv2.blur(value,(5,5))),(7,7))
    arr=np.stack([g[0]*7,g[1]*6,g[2]*6,
        g[2]*32/(1.8+bg), (texture(far)-texture(now))*13, bg*6],axis=2)
    return np.clip(np.concatenate([now,128+delta[2]*4,128+arr],axis=2),0,255).astype(np.uint8)


def extract(src, seq, rows, dest):
    directory=dest/key(seq)
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    paths=[]
    cache={}
    for i,(row,info) in enumerate(zip(seq,rows,strict=True)):
        links=data.prior(seq,i)
        require(row["digest"]==info["key"] and row["group"]==info["group"]
                and row["stamp"]==info["stamp"] and info["refs"]==links,"History changed")
        if not info["peaks"]:
            require(info["state"]!="ok","Missing peaks")
            continue
        require(links and info["state"]=="ok","No valid previous frames")
        out=directory/f"{i}.npy"
        stamp=out.with_suffix(".json")
        if not stamp.exists():
            for k in [i,*links]:
                if k not in cache:
                    cache[k]=decode(src,seq[k])
            offsets=[np.zeros(2)]+[data.translate(cache[k][1],cache[i][1]) for k in links]
            require(all(v is not None for v in offsets),"Unstable frame registration")
            batch=[]
            for peak in info["peaks"]:
                area=region(peak["box"])
                batch.append(channels([crop(cache[k][0],v,area)
                             for k,v in zip([i,*links],offsets)]))
            tmp=out.with_suffix(".partial")
            with tmp.open("wb") as stream:
                np.save(stream,np.stack(batch),allow_pickle=False)
            tmp.replace(out)
            lock(stamp,dict(record=pin(info),sha=data.file_sha(out)))
        item=read(stamp)
        require(item["record"]==pin(info) and item["sha"]==data.file_sha(out),
                "Candidate or feature changed")
        paths.append(dict(key=info["key"],file=out.relative_to(dest).as_posix(),**item))
        cache={k:v for k,v in cache.items() if row["stamp"]-seq[k]["stamp"]<=900}
    return paths


def build(root,dest,part,workers):
    src,inputs=source(root,part)
    seqs=data.partition(images_only(inputs))
    folder=dest/part
    directory=folder/"crops"
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    frozen=read(folder/"scan/index.json")
    lock(directory/"plan.json",dict(code=data.file_sha(Path(__file__)),scan=pin(frozen),
           source=pin(images_only(inputs))))
    cv2.setNumThreads(1)
    def group(seq):
        rows=archive(folder/"scan",seq)
        require(pin(rows)==frozen[key(seq)], "Peak list changed")
        return extract(src,seq,rows,directory)
    files=[]
    with ThreadPoolExecutor(workers) as pool:
        for i,paths in enumerate(pool.map(group,seqs),1):
            files.extend(paths)
            if i%10==0 or i==len(seqs):
                print(part,i,len(seqs),len(files),flush=True)
    lock(directory/"index.json",files)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("dest",type=Path)
    cli.add_argument("parts",nargs="+",choices=PARTS)
    cli.add_argument("--workers",type=int,default=5,choices=range(1,9))
    args=cli.parse_args()
    for part in args.parts:
        build(args.root,args.dest,part,args.workers)
