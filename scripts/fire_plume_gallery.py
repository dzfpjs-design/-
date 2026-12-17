"""Build a private local archive viewer. No service, live event or network calls."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import quote

import cv2
import numpy as np
import torch

from scripts.fire_burn_extent import TRUTH, INPUT, load_array, measure
from scripts.fire_extent_transfer import predict, folds
from scripts.fire_onset import read, fingerprint, require
from scripts.fire_plume_check import alternate
from scripts.fire_plume_policy import INPUTS
from scripts.fire_plume_predict import checked_plan
from scripts.fire_plume_results import evaluate


def photos(root, folder):
    library = root/"新增序列/hpwren"
    inputs = read(library/"inputs.json",INPUTS)
    results = alternate(evaluate(root, folder, "fresh"),checked_plan(folder/"dense")["rules"])
    groups = {}
    for x,row in zip(inputs,results,strict=True):
        src = (library/x["file"]).resolve()
        require(src.is_relative_to(library.resolve()) and
                fingerprint(src.read_bytes())==row["key"]==x["digest"],"Frame changed")
        tag = datetime.fromtimestamp(row["stamp"],timezone.utc)
        name = tag.strftime("%Y-%m-%d")+" · "+row["group"].split("_")[-1].replace("-mobo-c","").upper()
        entry = groups.setdefault(row["group"],dict(name=name,photos=[]))
        entry["photos"].append(dict(url=quote(src.relative_to(root.resolve()).as_posix()),
             clock=tag.strftime("%H:%M:%S"),seconds=row["seconds"],truth=row["truth"],
             pre=row["kind"]=="pre_onset",base=row["dual"],candidate=row["dual_single"],
             inner=row["inner_single"],more=row["supplement"]))
    return list(groups.values())


def png(dest, name, arr):
    ok,b = cv2.imencode(".png",arr)
    require(ok,"Image encoding failed")
    path = dest/(name+".png")
    path.write_bytes(b.tobytes())
    return quote(path.relative_to(dest.parent).as_posix())


def render(frame):
    # Fixed false-color stretch. These inputs contain no visible-light bands.
    a,b = np.moveaxis(frame[...,:2].astype(np.float32),-1,0)
    return np.clip(np.stack([.3*b+.3*a, a, b],axis=2)*(.06375),0,255).astype(np.uint8)


def outline(mask, rgba):
    layer = np.zeros((*mask.shape,4),np.uint8)
    layer[mask] = (*rgba,38)
    paths,_ = cv2.findContours(mask.astype(np.uint8),cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(layer,paths,-1,(*rgba,255),1)
    return layer


def satellite(root):
    folder = root/"火场边界"
    source = {x["key"]:x for x in read(folder/"inputs.json",INPUT)}
    dest = root/"周界复核图层"
    dest.mkdir(exist_ok=True,mode=0o700)
    transfer = folder/"edge-transfer"
    score = {s["key"]:s for s in read(transfer/"score.json")["records"]}
    truth = [r for r in read(folder/"labels.json",TRUTH) if r["usable"] and r["key"] in score]
    groups = folds(truth)
    result = []
    for r in truth:
        k = r["key"]
        entry = score[k]
        n = entry["fold"]
        model = read(transfer/f"model-{n}.json")
        require(k in groups[n] and model["train"]==sorted(set(score)-set(groups[n])),
                "Invalid held-out prediction")
        pair = load_array(folder,source[k],(2,512,512,3))
        target = load_array(folder,r,(512,512))==1
        valid, pred = predict(model["model"],pair)
        require(fingerprint(np.packbits(pred).tobytes())==entry["sha"] and
                measure(pred,valid,target.astype(np.uint8))==entry["edge"], "Score changed")
        data = r["record"]
        m = entry["edge"]
        result.append(dict(name=str(data["ig_date"])[:4]+" · "+data["fire_name"]+" · "+data["fire_id"][:2],
            iou=m["iou"],tp=m["tp"],fp=m["fp"],miss=m["target"]-m["tp"],
            urls=[png(dest,k+str(j),render(pair[j])) for j in (0,1)],
            dates=[f["utc"][:10] for f in source[k]["frames"]],
            truth=png(dest,k+"-ref",outline(target,(105,246,40))),
            pred=png(dest,k+"-est",outline(pred,(0,177,255))),
            gap=png(dest,k+"-gap",np.where(valid[...,None],0,
                    np.array([47,35,24,192],np.uint8)).astype(np.uint8))))
    return sorted(result,key=lambda v:v["iou"])


def build(root, folder):
    torch.set_num_threads(1)
    cv2.setNumThreads(1)
    photosets = photos(root, folder)
    fires = satellite(root)
    values = json.dumps(dict(sets=photosets,fires=fires),ensure_ascii=False,
                        allow_nan=False,separators=(",",":")).replace("<",r"\u003c")
    body = Path(__file__).with_suffix(".html").read_text().replace("/*DATA*/null",values)
    out = root/"火情影像复核.html"
    tmp = out.with_suffix(".partial")
    tmp.write_text(body,encoding="utf-8")
    tmp.replace(out)
    print(len(photosets),len(fires))


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("folder",type=Path)
    args = cli.parse_args()
    build(args.root,args.folder)
