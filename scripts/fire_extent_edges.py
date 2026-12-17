"""Exploratory edge and reverse-time hard negatives. Preserve the first run."""
import argparse
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts.fire_burn_extent import INPUT, TRUTH, describe, load_array, measure
from scripts.fire_extent_transfer import SEED, features, fit, folds, predict
from scripts.fire_onset import fingerprint, lock, read, require


def sample(pair, target, rng):
    good,x = features(pair)
    _,reverse = features(pair[::-1])
    def draw(a,mask,n):
        index = rng.choice(np.flatnonzero(good & mask),n)
        return a.reshape(-1,a.shape[-1])[index]
    edge = (target==2)
    if not (edge & good).any():
        edge = (target==0)
    batch = np.concatenate([draw(x,target==1,768),draw(x,target==0,768),
                            draw(x,edge,384),draw(reverse,target==1,384)])
    return batch, (np.arange(len(batch))<768).astype(np.float32)


def run(root):
    torch.set_num_threads(1)
    cv2.setNumThreads(1)
    baseline = root/"state-transfer"
    report = {r["key"]:r for r in read(baseline/"strict.json")["records"]}
    rows = [r for r in read(root/"labels.json",TRUTH) if r["usable"] and r["key"] in report]
    truth = {r["key"]:r for r in rows}
    images = {r["key"]:r for r in read(root/"inputs.json",INPUT)}
    parts = folds(rows)
    require(parts==read(baseline/"plan.json")["parts"],"Changed folds")
    folder = root/"edge-transfer"
    folder.mkdir(exist_ok=True,mode=0o700)
    lock(folder/"plan.json",dict(parts=parts,seed=SEED,source=INPUT,truth=TRUTH,
         code=fingerprint(Path(__file__).read_bytes()),
         dependencies=fingerprint((Path(__file__).parent/"fire_extent_transfer.py").read_bytes())))
    def pair(k):
        return load_array(root,images[k],(2,512,512,3))
    def mask(k):
        return load_array(root,truth[k],(512,512))
    rng = np.random.default_rng(SEED)
    samples = {k:sample(pair(k),mask(k),rng) for k in truth}
    output = []
    for n,test in enumerate(parts):
        train = sorted(set(truth)-set(test))
        model = fit(samples,train,n)
        lock(folder/f"model-{n}.json",dict(train=train,model=model))
        for k in test:
            x = pair(k)
            valid,pred = predict(model,x)
            _,rev = predict(model,x[::-1])
            metrics = measure(pred,valid,(mask(k)==1).astype(np.uint8))
            output.append(dict(key=k,fold=n,sha=fingerprint(np.packbits(pred).tobytes()),
                               reverse=int(rev.sum()),edge=metrics))
        print(n,len(test),flush=True)
    summary = describe(output,"edge")
    summary["reverse_over_ha"] = sum(i["reverse"]>=25 for i in output)
    summary["wins"] = {k:sum(i["edge"]["iou"]>report[i["key"]][k]["iou"] for i in output)
                       for k in ("learned","relative","center")}
    lock(folder/"score.json",dict(records=output,summary=summary))
    return summary


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    print(run(cli.parse_args().root))
