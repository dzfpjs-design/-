"""Sealed offline before/after footprint comparison. Never a live ignition signal."""
import argparse
import io
from pathlib import Path
from statistics import median

import cv2
import numpy as np

from scripts.fire_onset import fingerprint, lock, read, require, serialize
from scripts.fire_perimeter import terrain

INPUT = "23f6bfb185326ec8e9c79cd728e33c86b72bd8fb76bd22cf515be8dee6049224"
TRUTH = "1ced117d788988ccb80615f7409295b1cc27ad853eb0b64c7d11fb5ee29d7082"
MODES = ("center", "absolute", "relative")


def load_array(root, item, shape):
    f = root / item["file"]
    require(f.resolve().is_relative_to(root.resolve()), "Invalid sample path")
    blob = f.read_bytes()
    require(fingerprint(blob) == item["sha256"], "Damaged array")
    a = np.load(io.BytesIO(blob), allow_pickle=False)
    require(a.shape == shape, "Unexpected sampling grid")
    return a


def offsets_known(root, item):
    # This pinned collection only. A nominal raster offset can have already been
    # applied by the COG producer. Never infer it from the burn score.
    flags = []
    for frame in item["frames"]:
        path = root/"pieces"/(frame["key"]+".json")
        meta = read(path, frame["stac_sha256"])["properties"]
        flags.append(meta.get("earthsearch:boa_offset_applied") is True)
    require(len(flags)==2, "Missing observation metadata")
    return all(flags)


def nbr(data):
    # BOA-adjusted DNs. The common multiplicative factor cancels.
    nir, swir = np.moveaxis(data[..., :2].astype(np.float32), -1, 0)
    good = terrain(data) & (nir >= 0) & (swir >= 0) & (nir + swir > 0)
    return np.divide(nir-swir, nir+swir, out=np.zeros_like(nir), where=good), good


def patches(mask):
    mask = mask.astype(np.uint8)
    voted = cv2.boxFilter(mask, cv2.CV_16U, (3,3), normalize=False,
                          borderType=cv2.BORDER_CONSTANT) >= 5
    n, ids, stats, _ = cv2.connectedComponentsWithStats((mask & voted).astype(np.uint8), 8)
    keep = stats[:, cv2.CC_STAT_AREA] >= 25  # one hectare on the 20 m grid
    keep[0] = False
    return keep[ids]


def detect(data):
    before, after = (nbr(frame) for frame in data)
    valid = before[1] & after[1]
    change = before[0] - after[0]
    known = change[valid]
    if known.size:
        base = np.median(known)
        threshold = max(.20, float(base+3*1.4826*np.median(abs(known-base))))
    else:
        threshold = None
    y, x = np.ogrid[:valid.shape[0], :valid.shape[1]]
    center = (abs(y-(valid.shape[0]-1)/2) < 75) & (abs(x-(valid.shape[1]-1)/2) < 75)
    masks = {"absolute": patches(valid & (change >= .27)),
             "relative": patches(valid & (change >= (threshold if known.size else 3))),
             "center": center & valid}
    return valid, masks, threshold


def measure(pred, valid, target):
    # Do not include 240 m tolerance strip, water, invalid reflectance or missing pixels.
    inside = valid & (target == 1)
    outside = valid & (target == 0)
    total = int(inside.sum())
    far = int(outside.sum())
    require(total > 0 and far > 0, "Insufficient target or background")
    tp = int((inside & pred).sum())
    fp = int((outside & pred).sum())
    return dict(tp=tp, fp=fp, target=total, background=far, iou=tp/(total+fp),
                covered=tp/total, spill=fp/far, hectares=int(pred.sum())*.04)


def describe(records, mode):
    items = [d[mode] for d in records]
    sums = {k:sum(i[k] for i in items) for k in ("tp","fp","target","background")}
    return dict(**sums, median_iou=median(i["iou"] for i in items),
                median_coverage=median(i["covered"] for i in items),
                aggregate_iou=sums["tp"]/(sums["target"]+sums["fp"]),
                aggregate_precision=sums["tp"]/max(1,sums["tp"]+sums["fp"]),
                no_overlap=sum(i["tp"]==0 for i in items),
                above_half=sum(i["iou"]>=.5 for i in items),
                more_external_than_internal=sum(i["fp"]>i["tp"] for i in items))


def score(root):
    rows = read(root/"inputs.json", INPUT)
    forecasts = {}
    pins = []
    for item in rows:
        key = item["key"]
        require(key not in forecasts, "Repeated sample")
        valid, masks, threshold = detect(load_array(root, item, (2,512,512,3)))
        code = np.packbits(np.stack([valid, *(masks[m] for m in MODES)])).tobytes()
        verified = offsets_known(root,item)
        forecasts[key] = (valid, masks, threshold, verified)
        pins.append(dict(key=key, sha=fingerprint(code), threshold=threshold, verified=verified))
    frozen = dict(source=INPUT, code=fingerprint(Path(__file__).read_bytes()), records=pins)
    lock(root/"extent-boa-predictions.json", frozen)
    answers = read(root/"labels.json", TRUTH)
    require([x["key"] for x in answers] == list(forecasts), "Perimeter order differs")
    results = []
    for item in answers:
        if not item["usable"]:
            continue
        target = load_array(root, item, (512,512))
        valid, masks, threshold, verified = forecasts[item["key"]]
        metrics = {m:measure(masks[m], valid, target) for m in MODES}
        results.append(dict(key=item["key"], threshold=threshold, verified=verified, **metrics))
    checked = [r for r in results if r["verified"]]
    summary = {m:describe(checked,m) for m in MODES}
    summary["verified"] = len(checked)
    summary["all_assuming_offset_applied"] = {m:describe(results,m) for m in MODES}
    summary["wins_against_center"] = {
        m:sum(i[m]["iou"]>i["center"]["iou"] for i in checked) for m in MODES[1:]}
    lock(root/"extent-boa-score.json", dict(predictions=fingerprint(serialize(frozen)),
         truth=TRUTH, summary=summary, records=results))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(score(parser.parse_args().root))
