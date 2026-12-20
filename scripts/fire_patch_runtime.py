"""CPU inference from sealed local weights and a single JPEG/PNG, without workspace access."""

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

import numpy as np
from safetensors.torch import load, save
import torch

from scripts import fire_canopy as net, fire_patch_model as model
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish

data = model.data


def sources():
    return [sha256(Path(p).read_bytes()).hexdigest() for p in
            (__file__, net.__file__, net.images.runtime.__file__, model.__file__, data.__file__,
             data.pair.__file__, data.region.features.__file__, data.region.fit.head.__file__)]


def export(target, out):
    from scripts import fire_patch_infer as infer

    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    info = {}
    for mode in model.MODES:
        module, entry = infer.restore(target, mode, "cpu")
        blob = save({k: v.contiguous() for k, v in sorted(module.state_dict().items())})
        token = sha256(blob).hexdigest()
        path = out / (mode + ".safetensors")
        check(not path.is_symlink())
        if path.exists():
            read(path, token)
        else:
            publish(path, blob)
        info[mode] = dict(pin=token, strict=entry["calibration"]["cuts"]["strict"]["limit"])
    return freeze(out / "bundle.json", dict(
        checkpoint=infer.CHOSEN, heads=info, sources=sources(), detector=net.MODELS,
        encoder=data.region.features.source.PIN, field_evidence=False, acceptance=False, deploy=False))


def agree(boxes):
    """Nested levels of agreement. They share detectors, so this is not independent confirmation."""
    check(set(boxes) == set(model.MODES))
    for b in boxes.values():
        if b is not None:
            data.pair.valid([[1, b]])
    anchor, second, third = boxes["contrast"], boxes["visual"], boxes["scores"]
    pair = anchor if anchor and second and data.pair.iou(anchor, second) >= .5 else None
    all_three = pair if pair and third and min(data.pair.iou(third, v) for v in (pair, second)) >= .5 else None
    return dict(original=anchor, pair=pair, triple=all_three)


def private_read(path, token):
    check(not path.is_symlink() and path.is_file())
    return read(path, token)


class Detector:
    """Accept no event metadata, archive labels, trainer checkpoints or network URLs."""

    def __init__(self, heads, pin, detectors, encoder):
        private_folder(heads)
        spec = json.loads(private_read(heads / "bundle.json", pin))
        check(spec["sources"] == sources() and spec["encoder"] == data.region.features.source.PIN)
        check(spec["detector"] == {k: list(v) for k, v in net.MODELS.items()})
        check(spec["deploy"] is False and spec["acceptance"] is False and spec["field_evidence"] is False)
        check(set(spec["heads"]) == set(model.MODES))
        self.choices = {}
        for mode, cfg in spec["heads"].items():
            module = model.Refiner(mode)
            tensors = load(private_read(heads/(mode+".safetensors"), cfg["pin"]))
            module.load_state_dict(tensors, strict=True)
            check(math.isfinite(cfg["strict"]))
            self.choices[mode] = module.eval(), cfg["strict"]
        self.encoder = data.region.features.Backbone(private_read(encoder, spec["encoder"])).eval()
        self.nets = {}
        for k, (name, _, token) in net.MODELS.items():
            private_read(detectors / (name+".onnx"), token)
            self.nets[k] = net.load(detectors, k)

    @torch.inference_mode()
    def predict(self, jpeg):
        image = net.images.runtime._decode(jpeg)
        outputs = {k: net.detect(engine, image) for k, engine in self.nets.items()}
        items = [dict(item, key="image") for item in data.candidates(outputs)]
        if not items:
            return agree(dict.fromkeys(model.MODES))
        crops = np.stack([data.crop(image, r["box"])[:, :, ::-1] for r in items])
        fine, coarse = self.encoder(torch.from_numpy(crops).float().permute(0, 3, 1, 2)/127.5-1.)
        maps = torch.cat((fine.flatten(1), coarse.flatten(1)), dim=1).half()
        boxes = {}
        for mode, (head, threshold) in self.choices.items():
            value = model.infer(head, items, maps, "cpu")["image"]
            boxes[mode] = value["before"] if value["score"] > threshold else None
        return agree(boxes)


if __name__ == "__main__":
    os.umask(0o077)
    print(export(*map(Path, sys.argv[1:])))
