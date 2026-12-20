"""Complete a two-by-two input-size experiment on the same 208 open frames, without tuning."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from threading import local

import cv2
import numpy as np
import torch

from scripts import fire_region_burden as burden, fire_region_transfer as transfer
from scripts import fire_region_landscape as wide, fire_region_audit as audit
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish

MISSING = {"fit1024": (1024, False), "square1792": (1792, True)}


def prepare(image, edge, square):
    h, w = image.shape[:2]
    check(min(w, h) > 0 and w*h <= 48_000_000 and edge in (1024, 1792) and type(square) is bool)
    scale = edge / max(w, h)
    size = (edge, edge) if square else (round(w*scale), round(h*scale))
    check(min(size) > 0)
    view = cv2.resize(image, size, interpolation=cv2.INTER_LINEAR)
    padded = cv2.copyMakeBorder(view, 0, -size[1] % 32, 0, -size[0] % 32, cv2.BORDER_CONSTANT,
                               value=(114, 114, 114))
    batch = np.ascontiguousarray(padded[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32)
    batch /= 255
    return batch, size


def capture(root, target, paths, info, workers, name):
    output = target / name
    output.mkdir(mode=0o700, exist_ok=True)
    private_folder(output)
    binding = freeze(output / "plan.json", dict(info, name=name, inputs=MISSING[name]))
    names = sorted(wide.net.MODELS)
    cache = local()

    def infer(key):
        dest = output / (key + ".bin")
        path = dest.with_suffix(".json")
        check(not path.is_symlink() and not dest.is_symlink())
        if not path.exists():
            if not hasattr(cache, "nets"):
                cache.nets = {tag: wide.net.load(root / wide.net.HOME / "权重", tag) for tag in names}
            image = wide.net.images.runtime._decode(read(root / paths[key], key))
            batch, size = prepare(image, *MISSING[name])
            padded = (batch.shape[3], batch.shape[2])
            rows, body = {}, []
            for tag, engine in cache.nets.items():
                raw, = engine.run(None, {"images": batch})
                rows[tag] = wide.pixel.unproject(raw, (0, 0, *padded), size)
                body.append(raw.astype("<f4", copy=False).tobytes())
            data = b"".join(body)
            pin = sha256(data).hexdigest()
            if dest.exists():
                read(dest, pin)
            else:
                publish(dest, data)
            freeze(path, dict(plan=binding, key=key, raw=pin, size=size, padded=padded, outputs=rows))
        item = json.loads(path.read_bytes())
        check(item["key"] == key and item["plan"] == binding and set(item["outputs"]) == set(names))
        table = np.frombuffer(read(dest, item["raw"]), "<f4").reshape(len(names), 1, 5, -1)
        for tag, raw in zip(names, table, strict=True):
            check(item["outputs"][tag] ==
                  wide.pixel.unproject(raw, (0, 0, *item["padded"]), item["size"]))
        return key, item, sha256(path.read_bytes()).hexdigest()

    records, pins = {}, {}
    with ThreadPoolExecutor(workers) as pool:
        for k, item, pin in pool.map(infer, sorted(paths)):
            records[k], pins[k] = item, pin
            if len(pins) % 32 == 0:
                print(name, len(pins), flush=True)
    return records, freeze(output / "index.json", dict(frames=pins, plan=binding))


def run(root, previous, horizon, target, workers):
    check(1 <= workers <= 8)
    cv2.setNumThreads(1)
    torch.set_num_threads(2)
    prior = json.loads(read(target / "宽幅对照.json", burden.REPORT))
    result = json.loads(read(target / "宽幅预测.json", prior["prediction"]))
    recipe = json.loads(read(target / "评分方案.json", result["calibration"]))
    check(recipe["code"] == sha256(Path(transfer.model.__file__).read_bytes()).hexdigest())
    check(result["implementation"] == sha256(Path(transfer.__file__).read_bytes()).hexdigest())
    check(not prior["field_evidence"] and not prior["acceptance"] and prior["square"] == transfer.SQUARE)
    folder = target / "分辨率对照"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    paths = wide.replay.inputs(root, previous)["reset"]
    check(paths.keys() == result["rows"].keys() and len(paths) == 208)
    info = dict(keys=sorted(paths), reference=burden.REPORT, calibration=result["calibration"],
                models=wide.net.MODELS, acceptance=False, field_evidence=False,
                source=[sha256(Path(f).read_bytes()).hexdigest() for f in
                        (__file__, wide.__file__, wide.pixel.__file__, wide.net.__file__)])
    outputs = {}
    for name in MISSING:
        records, index = capture(root, folder, paths, info, workers, name)
        rows = transfer.score(root, horizon, paths, records, recipe)
        pin = freeze(folder / (name + ".json"), dict(index=index, rows=rows, recipe=result["calibration"]))
        outputs[name] = (records, rows, pin)

    # Finish both missing input geometries before relating any predictions to labels.
    packet = json.loads(read(target / "位置追溯.json", transfer.ceiling.DETAIL))
    ref = audit.study.previous.arms(horizon)["new_limit"]
    results = {}
    for name, (records, rows, pin) in outputs.items():
        cells = transfer.ceiling_report(folder / name, records, packet["groups"])
        answers = {k: dict(ref[k], strict=v["ranked"]) for k, v in rows.items()}
        stats, groups = transfer.assess.windows(root, previous, answers)
        traces = [g for g in groups if not g["control"]]
        timing = audit.study.first_report(traces)
        counts = {tag: row["arms"]["plus_strict"] for tag, row in stats.items()}
        check(timing["total"] == 50 and sum(timing["by_second"].values()) == counts["all"]["iou50"])
        pixels = [r["padded"][0]*r["padded"][1] for r in records.values()]
        results[name] = dict(prediction=pin, ceiling=transfer.ceiling.counts(cells),
                             counts=counts, timing=timing, mean_pixels=sum(pixels)/len(pixels))
        print(name, counts["all"]["iou50"], timing["first_correct"], counts["new_site"]["iou50"])
    return freeze(target / "分辨率对照.json", dict(
        reference=burden.REPORT, square=audit.REPORT, results=results, ranked_only=True,
        field_evidence=False, acceptance=False, workload_measured=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:5]), int(sys.argv[5])))
