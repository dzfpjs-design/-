"""Cache spatial support from the frozen single-image model for each candidate pair."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import torch

from scripts import fire_region_inputs as inputs, fire_region_model as region
from scripts import fire_horizon_compare as earlier, fire_horizon_replay as replay
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

fit = replay.fit
features = replay.features
BLOCK = 48
OUTPUTS = {
    "train": "5c721462a722dc92aea3c70cb56baece048bd738bad9af43aab5a6a1ac37836d",
    "valid": "c62cf9f6109054f8e6e6db271485c1d70c287e0a2e456304c9920398cefa4538",
}


def sources(root, previous, horizon, target):
    parts, files = fit.data.rows(root, previous, horizon / "补充图像")
    pairs = {}
    paths = {}
    for split in ("train", "valid"):
        folder = target / "区域候选" / split
        plan = json.loads((folder / "plan.json").read_bytes())
        pred = json.loads(read(folder / "outputs.json", OUTPUTS[split]))
        check(plan["keys"] == [r["digest"] for r in parts[split]]
              and plan["sources"] == digest(parts[split]) and plan["split"] == split)
        check(pred["plan"] == digest(plan) and not plan["field_evidence"] and not plan["acceptance"])
        check(sorted(pred["rows"]) == plan["keys"])
        pairs[split] = pred["rows"]
        paths[split] = {k: files[k] for k in pred["rows"]}
    opened = replay.replay.inputs(root, previous)
    raw = json.loads(read(horizon / "互证原框.json", earlier.BETWEEN))
    check(sorted(raw) == sorted(k for part in earlier.support.LENGTHS for k in opened[part]))
    paths["replay"] = {k: opened[part][k] for part in earlier.support.LENGTHS for k in opened[part]}
    pairs["replay"] = raw
    check(len(set().union(*paths.values())) == len(files) + 4318)
    return parts, pairs, paths


@torch.inference_mode()
def predict(detector, images):
    pixels = torch.from_numpy(np.stack(images)).to(detector.device, torch.float32).permute(0, 3, 1, 2)
    fine, coarse = detector.encoder(pixels / 127.5 - 1)
    output = detector.net(fine.half().float(), coarse.half().float())
    return output.cpu().numpy()


def recipe(pairs, cut):
    return dict(proposals={k: digest(v) for k, v in pairs.items()}, checkpoint=replay.NEW,
                foundation=features.source.PIN, minimum=region.FLOOR, support=region.SUPPORT,
                fixed=cut, batch=features.BATCH, block=BLOCK, device="mps",
                sources=[sha256(Path(s).read_bytes()).hexdigest() for s in
                         (__file__, inputs.__file__, region.__file__, replay.__file__,
                          region.pair.__file__, features.__file__, fit.head.boxmodel.__file__)],
                runtime=[torch.__version__, cv2.__version__, np.__version__],
                field_evidence=False, acceptance=False)


def extract(root, previous, horizon, target):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    output = target / "区域读数"
    output.mkdir(mode=0o700, exist_ok=True)
    private_folder(output)
    _, proposals, paths = sources(root, previous, horizon, target)
    net = replay.Detector(root, horizon / "抗干扰训练")
    base = freeze(output / "plan.json", recipe(proposals, net.cut))
    previous_outputs, _ = replay.load(horizon / "回放", earlier.REPLAY)
    known = {k: r for name in earlier.support.LENGTHS for k, r in previous_outputs[name].items()}
    index = {}
    with ThreadPoolExecutor(features.BATCH) as workers:
        for split, raw in proposals.items():
            kept = {k: found for k, v in sorted(raw.items()) if (found := region.proposals(**v))}
            keys = list(kept)
            pins = {}
            for offset in range(0, len(keys), BLOCK):
                part = keys[offset:offset+BLOCK]
                name = f"{split}-{offset:04d}.json"
                marker = output / (name + ".sha256")
                if marker.exists():
                    _, pin = replay.replay.verify(output, base, part, name)
                else:
                    rows = {}
                    for i in range(0, len(part), features.BATCH):
                        batch = part[i:i + features.BATCH]
                        images = list(workers.map(
                            lambda k: features.pixels(root, (k, paths[split][k])), batch))
                        maps = predict(net, images)
                        for k, feat in zip(batch, maps, strict=True):
                            rec = region.attach(kept[k], feat, fit.head.boxmodel.ANCHOR)
                            if split == "replay":
                                check(abs(rec["top"] - known[k]["logit"]) < .001
                                      and np.allclose(rec["box"], known[k]["box"], atol=.0001),
                                      "Full-frame head no longer matches the frozen replay")
                            rows[k] = rec
                    pin = freeze(output / name, dict(plan=base, rows=rows))
                    freeze(marker, pin)
                pins[name] = pin
                if not offset % 240:
                    print(split, offset, len(keys), flush=True)
            index[split] = pins
    return freeze(output / "index.json", dict(plan=base, blocks=index))


def load(target, pin, pairs):
    output = target / "区域读数"
    index = json.loads(read(output / "index.json", pin))
    plan = json.loads(read(output / "plan.json", index["plan"]))
    check(plan == recipe(pairs, plan["fixed"]) and pairs.keys() == index["blocks"].keys())
    results = {}
    for split, group in pairs.items():
        records = {}
        expected = {k for k, frame in group.items() if region.proposals(**frame)}
        for name, key in index["blocks"][split].items():
            check(Path(name).name == name)
            saved = json.loads(read(output / name, key))
            check(saved["plan"] == index["plan"] and not saved["rows"].keys() & records.keys())
            records.update(saved["rows"])
        check(records.keys() == expected)
        results[split] = {k: records.get(k, {}).get("records", []) for k in group}
    return plan["fixed"], results


if __name__ == "__main__":
    print(extract(*map(Path, sys.argv[1:])))
