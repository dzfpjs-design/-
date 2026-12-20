"""Transfer the square-input rules unchanged to the wider development replay."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import torch

from scripts import fire_region_ceiling as ceiling, fire_region_landscape as wide
from scripts import fire_region_extract as extract, fire_region_model as model
from scripts import fire_still_assess as assess, fire_region_audit as audit
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

SQUARE = "e42c15278d1828f0745f0cf131076b418e0d9a2b46c81c83c923fbc96a46bb01"


def load(directory, token, paths):
    index = json.loads(read(directory / "index.json", token))
    spec = json.loads(read(directory / "plan.json", index["plan"]))
    check(spec["keys"] == sorted(paths) == sorted(index["frames"]))
    check(spec["edge"] == wide.EDGE and not spec["acceptance"] and not spec["field_evidence"])
    check(spec["source"][0] == sha256(Path(wide.__file__).read_bytes()).hexdigest())
    records = {}
    for k, pin in index["frames"].items():
        item = json.loads(read(directory / (k + ".json"), pin))
        check(item["plan"] == index["plan"] and item["key"] == k)
        check(item["outputs"].keys() == set(model.pair.MODELS))
        records[k] = item
    return records


def score(root, horizon, files, records, recipe):
    network = extract.replay.Detector(root, horizon / "抗干扰训练")
    check(network.cut == recipe["cuts"]["fixed"])
    keys = sorted(records)
    result = {}
    for offset in range(0, len(keys), extract.features.BATCH):
        batch = keys[offset:offset + extract.features.BATCH]
        images = [extract.features.pixels(root, (k, files[k])) for k in batch]
        maps = extract.predict(network, images)
        for k, y in zip(batch, maps, strict=True):
            choices = model.proposals(**records[k]["outputs"])
            local = model.attach(choices, y, extract.fit.head.boxmodel.ANCHOR)["records"]
            result[k] = model.decisions(local, recipe["cuts"], recipe["weights"])
    return result


def ceiling_report(directory, records, groups):
    """Use annotation-selected output cells only here, never to select a user-facing box."""
    rows = []
    names = sorted(model.pair.MODELS)
    for g in groups:
        maxima = []
        retained = False
        for f in g["frames"]:
            key = f["key"]
            record = records[key]
            raw = np.frombuffer(read(directory/(key + ".bin"), record["raw"]), "<f4")
            for name, y in zip(names, raw.reshape(len(names), 1, 5, -1), strict=True):
                unpadded = wide.normalize(y, record["padded"], record["size"])
                best = ceiling.diagnostic(unpadded, f["boxes"])
                if best:
                    maxima.append(best["score"])
                for _, box in record["outputs"][name]:
                    if assess.matches(box, f["boxes"])["iou50"]:
                        retained = True
        rows.append(dict(maximum=max(maxima, default=None), retained=retained,
                         original_stage=g["stage"], outside=g["outside"]))
    return rows


def run(root, previous, horizon, target, token):
    torch.set_num_threads(4)
    wide.cv2.setNumThreads(1)
    directory = target / "宽幅检测"
    files = wide.replay.inputs(root, previous)["reset"]
    records = load(directory, token, files)
    baseline = json.loads(read(target / "区域比较.json", audit.REPORT))
    recipe = json.loads(read(target / "评分方案.json", baseline["plan"]))
    decisions = score(root, horizon, files, records, recipe)
    prediction = freeze(target / "宽幅预测.json", dict(
        index=token, calibration=baseline["plan"], field_evidence=False, acceptance=False,
        implementation=sha256(Path(__file__).read_bytes()).hexdigest(), rows=decisions))
    packet = json.loads(read(target / "位置追溯.json", ceiling.DETAIL))
    earlier = json.loads(read(target / "候选框上限.json", SQUARE))
    check(earlier["labels"] == ceiling.DETAIL)
    rows = ceiling_report(directory, records, packet["groups"])
    peaks = dict(all=ceiling.counts(rows),
                 no_pair=ceiling.counts([v for v in rows if v["original_stage"] == "no_pair"]),
                 unseen_code=ceiling.counts([v for v in rows if v["outside"]]))
    reference = audit.study.previous.arms(horizon)["new_limit"]
    report = {}
    for name in model.METHODS:
        answers = {k: dict(reference[k], strict=v[name]) for k, v in decisions.items()}
        stats, groups = assess.windows(root, previous, answers)
        before = baseline["methods"][name]["attention"]["views"]
        after = {g["id"]: audit.study.first_prompt(g) for g in groups if not g["control"]}
        check(before.keys() == after.keys())
        changes = Counter((before[k]["accurate"] is not None, after[k]["accurate"] is not None) for k in before)
        report[name] = dict(
            counts={tag: sample["arms"]["plus_strict"] for tag, sample in stats.items()},
            first_correct=sum(v["first_correct"] for v in after.values()),
            comparison=dict(gains=changes[False, True], losses=changes[True, False],
                            retained=changes[True, True], neither=changes[False, False]),
            timing=after)
        print(name, report[name]["counts"]["all"], report[name]["comparison"])
    print(peaks)
    return freeze(target / "宽幅对照.json", dict(ceiling=peaks, square=SQUARE, prediction=prediction,
                                              results=report, acceptance=False, field_evidence=False))


if __name__ == "__main__":
    print(run(*map(Path, sys.argv[1:5]), sys.argv[5]))
