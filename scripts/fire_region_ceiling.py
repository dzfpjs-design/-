"""Measure how much of the marked smoke ever reaches the first eight proposals.

The detector sees no answers. Only the subsequent diagnostic matches its full output
to annotations. Never expose the annotation-selected box as a model prediction.
"""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from threading import local

import numpy as np

from scripts import fire_canopy as net, fire_region_audit as audit
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

DETAIL = "093bf3168d7e658df574a85dcf25e05006667c82d1af35ed207f662f3e4db4a4"
SPEC = (1, 5, 21504)


class Recorder:
    def __init__(self, model):
        self.model = model

    def run(self, outputs, feeds):
        items = self.model.run(outputs, feeds)
        self.raw, = items
        return items


def cache(root, paths, proposals, output):
    output.mkdir(exist_ok=True, mode=0o700)
    private_folder(output)
    names = tuple(sorted(net.MODELS))
    binding = freeze(output / "plan.json", dict(
        keys=sorted(paths), models=net.MODELS, exact=audit.study.previous.compare.BETWEEN,
        shape=SPEC, names=names, source=sha256(Path(__file__).read_bytes()).hexdigest(),
        acceptance=False, field_evidence=False,
    ))
    worker = local()

    def capture(key):
        dest = output / (key + ".bin")
        sidecar = dest.with_suffix(".json")
        if not sidecar.exists():
            if not hasattr(worker, "models"):
                worker.models = {k: Recorder(net.load(root / net.HOME / "权重", k)) for k in names}
            img = net.images.runtime._decode(read(root / paths[key], key))
            frames = []
            for name, model in worker.models.items():
                check(net.detect(model, img) == proposals[key][name], "Detector changed")
                check(model.raw.shape == SPEC and model.raw.dtype == np.float32)
                frames.append(model.raw.astype("<f4", copy=False).tobytes())
            data = b"".join(frames)
            if dest.exists():
                check(not dest.is_symlink() and dest.read_bytes() == data)
            else:
                publish(dest, data)
            freeze(sidecar, dict(binding=binding, key=key, raw=sha256(data).hexdigest()))
        check(not dest.is_symlink() and not sidecar.is_symlink())
        receipt = json.loads(sidecar.read_bytes())
        check(receipt["key"] == key and receipt["binding"] == binding)
        data = read(dest, receipt["raw"])
        values = np.frombuffer(data, dtype="<f4").reshape(len(names), *SPEC)
        for name, raw in zip(names, values, strict=True):
            check(net.choose(raw) == proposals[key][name])
        return key, receipt["raw"]

    with ThreadPoolExecutor(3) as pool:
        pins = dict(pool.map(capture, sorted(paths)))
    return pins, names, freeze(output / "index.json", dict(binding=binding, frames=pins))


def diagnostic(raw, boxes):
    x, y, w, h, p = np.asarray(raw[0], dtype=np.float64)
    check(len(boxes) > 0 and np.isfinite(raw).all() and ((p >= 0) & (p <= 1)).all())
    lo = np.maximum(0., np.stack([x-w*.5, y-h*.5], axis=1)/1024)
    hi = np.minimum(1., np.stack([x+w*.5, y+h*.5], axis=1)/1024)
    areas = np.maximum(hi-lo, 0.).prod(axis=1)
    best = np.zeros(len(p))
    for box in boxes:
        check(audit.assess.compare.valid(box))
        hit = np.maximum(0., np.minimum(hi, box[2:]) - np.maximum(lo, box[:2])).prod(axis=1)
        best = np.maximum(best, hit/(areas + audit.model.pair.area(box) - hit))
    matches = np.flatnonzero(best >= .5)
    if not len(matches):
        return None
    winner = matches[p[matches].argmax()]
    return dict(score=float(p[winner]), iou=float(best[winner]),
                rank=1+int((p > p[winner]).sum())+int((p[:winner] == p[winner]).sum()))


def counts(entries):
    values = [e["maximum"] for e in entries]
    return dict(total=len(values), any_box=sum(v is not None for v in values),
                above_min=sum(v is not None and v >= .001 for v in values),
                above_pair_floor=sum(v is not None and v >= .02 for v in values),
                above_original=sum(v is not None and v >= .2 for v in values),
                in_top_eight=sum(e["retained"] for e in entries))


def run(root, previous, horizon, target):
    paths = audit.study.extract.replay.replay.inputs(root, previous)["reset"]
    original = json.loads(read(horizon / "互证原框.json", audit.study.previous.compare.BETWEEN))
    check(len(paths) == 208 and paths.keys() <= original.keys())
    output = target / "检测器原始输出"
    pins, names, binding = cache(root, paths, original, output)
    print("Verified", len(paths), "frames", binding, flush=True)
    packet = json.loads(read(target / "位置追溯.json", DETAIL))
    check(packet["report"] == audit.REPORT and not packet["acceptance"])
    traces = []
    for group in packet["groups"]:
        frames = {}
        values = []
        for f in group["frames"]:
            key = f["key"]
            data = read(output / (key+".bin"), pins[key])
            raw = np.frombuffer(data, dtype="<f4").reshape(len(names), *SPEC)
            hits = {name: diagnostic(frame, f["boxes"]) for name, frame in zip(names, raw, strict=True)}
            frames[key] = hits
            values.extend(hit["score"] for hit in hits.values() if hit)
        traces.append(dict(frames=frames, maximum=max(values, default=None), outside=group["outside"],
                           stage=group["stage"], retained=any(f["any_single"] for f in group["frames"])))
    cohorts = dict(all=traces, no_pair=[r for r in traces if r["stage"]=="no_pair"],
                   unseen_code=[r for r in traces if r["outside"]])
    report = {tag: counts(rows) for tag, rows in cohorts.items()}
    check(report["all"]["in_top_eight"] == packet["all"]["raw_single"])
    print(report)
    return freeze(target / "候选框上限.json", dict(
        blind=False, acceptance=False, field_evidence=False, inference=binding,
        labels=DETAIL, report=report, rows=traces, images=digest(sorted(paths))))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
