"""Local development inference with shared detector and feature passes, no field connection."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from safetensors.torch import load, save
import torch

from scripts import fire_patch_runtime as core, fire_station_eval as evaluation
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

REPORT = "d5ae31c188a58342e8b801496d9149c62f166520ee819e7ad19592ef2b21edb6"
MODES = ("prior", "contrast", "contrast_extra")


def export(patches, target):
    out = target / "离线复核"
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    ref = json.loads(read(target / "多站复测.json", REPORT))
    folder = target / "多站重训"
    manifest = json.loads(read(folder/"predictions.json", ref["forecasts"]))
    models = {}
    for name in MODES:
        if name == "prior":
            head, record = evaluation.audit.infer.restore(patches, "contrast", "cpu")
            threshold = record["calibration"]["cuts"]["strict"]["limit"]
        else:
            head, record = evaluation.fit.restore(patches, target, manifest["index"], name, "cpu")
            threshold = record["cuts"]["strict"]["limit"]
        blob = save({k: v.contiguous() for k, v in sorted(head.state_dict().items())})
        pin = sha256(blob).hexdigest()
        path = out/(name+".safetensors")
        check(not path.is_symlink())
        if not path.exists():
            publish(path, blob)
        read(path, pin)
        models[name] = dict(weights=pin, threshold=threshold)
    return freeze(out/"bundle.json", dict(
        models=models, origin=REPORT, sources=core.sources(), implementation=sha256(Path(__file__).read_bytes()).hexdigest(),
        encoder=core.data.region.features.source.PIN, detector=core.net.MODELS,
        field_evidence=False, acceptance=False, deploy=False))


class Local:
    def __init__(self, folder, pin, models, encoder):
        private_folder(folder)
        spec = json.loads(core.private_read(folder/"bundle.json", pin))
        check(spec["origin"] == REPORT and spec["sources"] == core.sources())
        check(spec["implementation"] == sha256(Path(__file__).read_bytes()).hexdigest())
        check(spec["encoder"] == core.data.region.features.source.PIN)
        check(spec["detector"] == {k: list(v) for k, v in core.net.MODELS.items()})
        check(spec["deploy"] is False and spec["acceptance"] is False and spec["field_evidence"] is False)
        check(set(spec["models"]) == set(MODES))
        self.heads = {}
        for name in MODES:
            cfg = spec["models"][name]
            learner = core.model.Refiner("contrast")
            learner.load_state_dict(load(core.private_read(folder/(name+".safetensors"), cfg["weights"])), strict=True)
            check(math.isfinite(cfg["threshold"]))
            self.heads[name] = learner.eval(), cfg["threshold"]
        self.encoder = core.data.region.features.Backbone(core.private_read(encoder, spec["encoder"])).eval()
        self.detectors = {}
        for name, (file, _, token) in core.net.MODELS.items():
            core.private_read(models/(file+".onnx"), token)
            self.detectors[name] = core.net.load(models, name)

    @torch.inference_mode()
    def predict(self, raw):
        image = core.net.images.runtime._decode(raw)
        proposals = {k: core.net.detect(net, image) for k, net in self.detectors.items()}
        rows = [dict(r, key="image") for r in core.data.candidates(proposals)]
        if not rows:
            return dict.fromkeys(MODES)
        batch = np.stack([core.data.crop(image, r["box"])[:, :, ::-1] for r in rows])
        fine, deep = self.encoder(torch.from_numpy(batch).float().permute(0, 3, 1, 2)/127.5-1)
        maps = torch.cat((fine.flatten(1), deep.flatten(1)), dim=1).half()
        out = {}
        for name, (net, threshold) in self.heads.items():
            item = core.model.infer(net, rows, maps, "cpu")["image"]
            out[name] = dict(score=item["score"], before=item["before"], prompt=item["score"] > threshold)
        return out


def replay(root, previous, target, pin, workers, limit):
    check(1 <= workers <= 12)
    torch.set_num_threads(1)
    src = core.data.region.replay.replay.inputs(root, previous)
    paths = {**src["reset"], **src["france"]}
    for name in ("watch", "clear"):
        paths.update({k: src[name][k] for k in sorted(src[name])[:32]})
    check(len(paths) == 1502 and 1 <= limit <= len(paths))
    folder = target / "逐图复核"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    plan = freeze(folder/"plan.json", dict(keys=sorted(paths), model=pin, workers=workers, runtime=str(torch.__version__),
                                          device="cpu", field_evidence=False, acceptance=False))
    detector = Local(target/"离线复核", pin, root/core.net.HOME/"权重", root/"SmokeyNet/smokeynet.onnx")

    def process(key):
        path = folder/(key+".json")
        check(not path.is_symlink())
        if not path.exists():
            raw = read(root/paths[key], key)
            t = perf_counter()
            outputs = detector.predict(raw)
            freeze(path, dict(plan=plan, key=key, outputs=outputs, ms=(perf_counter()-t)*1000))
        row = json.loads(path.read_bytes())
        check(row["plan"] == plan and row["key"] == key and set(row["outputs"]) == set(MODES))
        return key, digest(row)

    keys = sorted(paths)
    ids = {}
    checkpoint = folder/"resume.json"
    if checkpoint.exists():
        old = json.loads(checkpoint.read_bytes())
        check(old["plan"] == plan and old["ids"].keys() == set(keys[:24]))
        first = keys[0]
        expected = json.loads(read(folder/(first+".json"), old["ids"][first]))["outputs"]
        try:
            detector.predict(b"")
        except ValueError:
            pass
        else:
            raise ValueError("Invalid image accepted")
        check(detector.predict(read(root/paths[first], first)) == expected)
    else:
        check(limit == 24)
        old = None
    with ThreadPoolExecutor(workers) as pool:
        for key, token in pool.map(process, keys[:limit]):
            ids[key] = token
            if len(ids) % 150 == 0:
                print(len(ids), flush=True)
    if limit == 24:
        return freeze(checkpoint, dict(plan=plan, ids=ids))
    check(limit == len(keys) and old and old["ids"].items() <= ids.items())
    return freeze(folder/"index.json", dict(
        plan=plan, ids=ids, resumed=24, corrupt_input_retry=True, field_evidence=False, acceptance=False))


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "export":
        print(export(*map(Path, sys.argv[2:])))
    else:
        check(sys.argv[1] == "replay")
        print(replay(*map(Path, sys.argv[2:5]), sys.argv[5], int(sys.argv[6]), int(sys.argv[7])))
