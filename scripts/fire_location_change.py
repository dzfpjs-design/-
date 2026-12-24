"""Past-only DINOv2 change at an unreported position. Offline, no learned thresholds or live calls."""
import argparse
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

from scripts import fire_subspace_score as base
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import read, require, serialize

COUNT = 5
VERSION = "e262c69d0e55e3b93e1cc00b4605e2f81ba6103b9ccc6e97531ff0d1454c6ca8"


def inventory(root, old):
    panels, bounds = base.verified(old)
    tables = base.cite.opened(base.replay.citation(root))
    require(tables.keys() == panels["cite"].keys(), "Camera archive changed")
    folder = root/"固定机位位移与烟雾时序-0207/定位"
    index = base.cite.verified_json(folder/"boxes-index.json", base.shift.BOXES)
    clips = {}
    for key, (rec, images, votes, _) in tables.items():
        require(rec["split"] in ("train", "val"), "Unopened camera")
        packet = base.cite.verified_json(folder/(key+".json"), index["views"][key])
        weak = {v["i"]:v for v in base.shift.packets.verify(packet,index["plan"],key,votes)}
        rows = []
        for i, (img, vote, frozen) in enumerate(zip(images,votes,panels["cite"][key],strict=True)):
            require(img["sha256"]==vote["sha256"]==frozen["key"] and
                    vote["epoch"]+rec["frames"][0]["epoch"]==frozen["stamp"]==rec["frames"][i]["epoch"],
                    "Wrong exposure")
            candidate = weak.get(i)
            before = base.alternatives(vote, candidate, frozen, bounds)
            box = None
            if not before["original"] and candidate and candidate["score"]>=.2:
                box = candidate["box"]
            rows.append(dict(sha=img["sha256"], file=img["file"], stamp=frozen["stamp"],
                             state=frozen["state"], count=frozen["registered"],
                             prior=frozen["history"][-COUNT:], box=box,
                             original=before["original"], supported=before["supported"]))
        clips[key] = rows
    return tables, clips


def selection(rows):
    """Only the five most recent successfully aligned exposures qualify."""
    jobs = []
    for i,row in enumerate(rows):
        if not row["box"] or row["state"]!="available":
            continue
        require(i>=COUNT and row["count"]>=COUNT and
                row["prior"]==[v["sha"] for v in rows[i-COUNT:i]] and
                len(set(row["prior"]+[row["sha"]]))==COUNT+1 and
                all(30<=rows[j]["stamp"]-rows[j-1]["stamp"]<=120
                    for j in range(i-COUNT+1,i+1)), "Unverified camera history")
        jobs.append(i)
    return jobs


def unit(x):
    norm = np.linalg.norm(x, axis=-1, keepdims=True)
    require(np.isfinite(norm).all() and (norm>0).all(), "Invalid feature norm")
    return x/norm


def percentile(change, box):
    """Compare every valid placement of this rectangle, with no padded pixels."""
    h,w = change.shape
    x,y,r,b = box
    require(0<=x<r<=1 and 0<=y<b<=1 and np.isfinite(change).all(), "Invalid change field")
    i,j = int(x*w),int(y*h)
    a,c = int(np.ceil(r*w))-i, int(np.ceil(b*h))-j
    ii = cv2.integral(change.astype(np.float64))
    sums = ii[c:,a:]-ii[c:,:-a]-ii[:-c,a:]+ii[:-c,:-a]
    # A tied or globally changed field cannot win by position or floating error.
    return float(np.mean(sums < sums[j,i]-1.e-6*a*c))


def measure(frames, box):
    """Current vs past centroid. Historical controls never use the current image."""
    require(len(frames)==COUNT+1, "Expected five prior pictures")
    past = frames[:-1]
    total = np.add.reduce(past)
    def rank(x, reference):
        return percentile(1.-np.einsum("ijk,ijk->ij",x,unit(reference)),box)
    return dict(now=rank(frames[-1],total), prior=[rank(x,total-x) for x in past])


def increased(record):
    prior, now = record["prior"],record["now"]
    require(len(prior)==COUNT and all(type(x) is float and 0<=x<=1 for x in [now,*prior]),
            "Invalid percentile")
    return now>=.95 and now>max(prior)


def infer(root, rows, jobs, encoder):
    features, predictions = {}, {}
    needed = sorted({k for i in jobs for k in range(i-COUNT,i+1)})
    source = base.replay.citation(root)
    clock = perf_counter()
    for start in range(0,len(needed),2):
        batch = needed[start:start+2]
        images = []
        for j in batch:
            raw = base.cite.boxes.read(source, rows[j])
            img = cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_IGNORE_ORIENTATION|cv2.IMREAD_COLOR)
            require(img is not None,"Invalid source")
            images.append(img)
        for j,feature in zip(batch,encoder(images),strict=True):
            features[j] = unit(feature.astype(np.float32))
            if j in jobs:
                predictions[str(j)] = measure([features[k] for k in range(j-COUNT,j+1)],rows[j]["box"])
            features.pop(j-COUNT,None)
            # Images across separate groups of weak candidates are not reused.
            for k in list(features):
                if k<j-COUNT:
                    del features[k]
    return dict(count=len(needed),scores=predictions,elapsed=perf_counter()-clock)


def extract(root, old, out, device):
    import torch
    import transformers
    from safetensors.torch import load_file
    from scripts import fire_vision_cache as vision
    folder = root/"烟羽专用训练/verify1/encoder"
    vision.acquire(folder,False)
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    net = transformers.Dinov2Model(transformers.Dinov2Config.from_json_file(str(folder/"config.json")))
    net.load_state_dict(load_file(str(folder/"model.safetensors"),device="cpu"),strict=True)
    net.eval().to(device)
    def encoder(batch):
        rgb = [np.ascontiguousarray(cv2.resize(im,(vision.W*vision.PATCH,vision.H*vision.PATCH),
                                              interpolation=cv2.INTER_AREA)[:,:,::-1]) for im in batch]
        return vision.encode(net,rgb,device)
    _, clips = inventory(root,old)
    spec = seal(out/"protocol.json",dict(run=base.RUN, model=vision.REVISION,device=device,
        torch=str(torch.__version__),transformers=transformers.__version__,cv=cv2.__version__,numpy=np.__version__,
        inventory=digest(serialize(clips)),source=digest(Path(__file__).read_bytes()),
        image=digest(Path(vision.__file__).read_bytes()),baseline=digest(Path(base.__file__).read_bytes())))
    pins = {}
    total = 0
    for key,rows in clips.items():
        jobs = selection(rows)
        block = digest(serialize([spec,key,rows]))
        file = out/"clips"/(block+".json")
        marker = file.with_suffix(".receipt")
        if not marker.exists():
            data = infer(root,rows,jobs,encoder)
            pin = seal(file,dict(block=block,**data)) if not file.exists() else digest(file.read_bytes())
            recovered = read(file,pin)
            require(recovered["block"]==block and recovered["count"]==data["count"]
                    and recovered["scores"]==data["scores"], "Unfinished checkpoint differs")
            seal(marker,dict(pin=pin))
        pin = read(marker)["pin"]
        saved = read(file,pin)
        require(saved["block"]==block and set(saved["scores"])==set(map(str,jobs)), "Broken checkpoint")
        total += saved["count"]
        pins[key] = pin
        if len(pins)%10==0:
            print(len(pins),total,flush=True)
    return seal(out/"index.json",dict(spec=spec,files=pins))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    for key in ("root","old","out"):
        parser.add_argument(key,type=Path)
    parser.add_argument("--device",choices=("mps","cpu"),default="mps")
    args=parser.parse_args()
    print(extract(args.root,args.old,args.out,args.device))
