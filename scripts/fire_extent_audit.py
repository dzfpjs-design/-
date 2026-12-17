"""Reproduce held-out masks and charge every visible edge pixel to its prediction."""
import argparse
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts.fire_burn_extent import INPUT, TRUTH, describe, load_array, detect, measure
from scripts.fire_extent_transfer import predict, folds
from scripts.fire_onset import fingerprint, lock, read, require


def cases(root):
    torch.set_num_threads(1)
    cv2.setNumThreads(1)
    d = root/"state-transfer"
    plan = read(d/"plan.json")
    images = {i["key"]:i for i in read(root/"inputs.json", INPUT)}
    good = {i["key"] for i in read(root/"extent-boa-score.json")["records"] if i["verified"]}
    truth = [i for i in read(root/"labels.json",TRUTH) if i["usable"] and i["key"] in good]
    require(plan["parts"]==folds(truth),"State split differs")
    truth = {i["key"]:i for i in truth}
    for n, batch in enumerate(plan["parts"]):
        bundle = read(d/f"model-{n}.json")
        require(bundle["train"]==sorted(good-set(batch)),"Holdout contamination")
        pins = read(d/f"out-{n}.json")
        for key in batch:
            source = load_array(root,images[key],(2,512,512,3))
            label = load_array(root,truth[key],(512,512))
            valid, predicted = predict(bundle["model"],source)
            require(fingerprint(np.packbits(predicted).tobytes())==pins[key], "Changed prediction")
            _, masks, _ = detect(source)
            masks["learned"] = predicted
            # Diagnostic only. Reversing the same pair is not verified non-fire evidence.
            _, reversed_pair = predict(bundle["model"],source[::-1])
            yield images[key],truth[key],source,label,valid,masks,reversed_pair


def audit(root):
    rows = []
    for image,_,_,label,valid,masks,reversed_pair in cases(root):
        strict = (label==1).astype(np.uint8)
        metrics = {k:measure(m,valid,strict) for k,m in masks.items()}
        rows.append(dict(key=image["key"],reverse=int(reversed_pair.sum()),**metrics))
    summary = {k:describe(rows,k) for k in ["center","absolute","relative","learned"]}
    summary["reverse_over_ha"] = sum(i["reverse"]>=25 for i in rows)
    summary["wins"] = {k:sum(i["learned"]["iou"]>i[k]["iou"] for i in rows)
                       for k in ["center","relative"]}
    lock(root/"state-transfer/strict.json",dict(records=rows,summary=summary))
    return summary


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    print(audit(cli.parse_args().root))
