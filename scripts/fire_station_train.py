"""Apply cross-fitted epoch choices, with a separate ablation for anonymous training photos."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import torch

from scripts import fire_station_fold as fold, fire_station_extra as extra
from scripts import fire_patch_infer as previous_model
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

base, model = fold.base, fold.model
FOLDS = "b7e5cd5414ec8f71381a4a527472846b6fa09ee245bfde18c2fa9613bd9cd9e6"
REUSE = "92de5a54f07bdf86d4c4ff7ccf977ca4f78e8957c1225c923efc595f3e57cdc5"


def existing(patches, epoch, valid):
    """Reuse the exact full training split, optimizer and initialization from the previous run."""
    folder = patches / "专项训练"
    selected = json.loads(read(folder / "chosen.json", previous_model.CHOSEN))
    item = json.loads(read(folder / "contrast/07.json", REUSE))
    check(item["plan"] == selected["plan"] == digest(base.specification()))
    check(epoch == item["epoch"] and item["mode"] == "contrast")
    learner = model.Refiner("contrast").to("mps")
    w = item["weights"]
    base.head.restore(learner, read(base.head.snapshot_path(folder/"contrast", w), w))
    check(digest(model.infer(learner, *valid, "mps")) == item["valid"])
    return learner, w


def calibrate(net, valid, truth):
    """Calibration uses original anchors, never their regressed positions."""
    best = model.infer(net, *valid, "mps")
    chosen = {k: dict(p, box=p["before"]) for k, p in best.items()}
    cuts = model.calibrate(truth, chosen)["cuts"]
    check(cuts["strict"]["negative"] == 0 and cuts["review"]["negative"] <= len(truth)//50)
    return dict(cuts=cuts, validation=digest(best))


def run(root, previous, horizon, older, patches, target, extra_pin):
    torch.set_num_threads(4)
    chosen = json.loads(read(target/"站点轮换/selected.json", FOLDS))
    check(not chosen["acceptance"] and not chosen["deploy"] and not chosen["field_evidence"])
    out = target / "多站重训"
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    rows, samples = base.inputs(root, previous, horizon, older, patches, ("train", "valid"), "mps")
    check(digest(fold.task(rows["train"])) == chosen["plan"])
    fold.disjoint(rows["train"], rows["valid"])
    extra_rows, items, maps = extra.load(target, extra_pin)
    check(not {r["digest"] for r in extra_rows} & {r["digest"] for s in rows.values() for r in s})
    check(all(r["event"] == "undated" and r["site"] == "anonymous" for r in extra_rows))
    augmented = (samples["train"][0] + items, torch.cat((samples["train"][1], maps)))
    plan = freeze(out/"plan.json", dict(
        folds=FOLDS, extra=extra_pin, samples=base.INDEX, original=REUSE,
        extra_records=len(extra_rows), code=sha256(Path(__file__).read_bytes()).hexdigest(),
        original_boxes=True, field_evidence=False, acceptance=False, deploy=False))
    results = {}
    for method in fold.METHODS:
        n = chosen["chosen"][method]["epoch"]
        for include in (False, True):
            name = method + ("_extra" if include else "")
            if name == "contrast":
                net, token = existing(patches, n, samples["valid"])
            else:
                logs = fold.fit(out/name, plan, method, rows["train"] + (extra_rows if include else []),
                                rows["valid"], augmented if include else samples["train"], samples["valid"], n)
                net = model.Refiner("contrast").to("mps")
                token = logs[-1]["weights"]
                base.head.restore(net, read(base.head.snapshot_path(out/name, token), token))
                snapshot = json.loads(read(out/name/f"{n:02d}-held.json", logs[-1]["held"]))
                check(digest(snapshot["rows"]) == digest(model.infer(net, *samples["valid"], "mps")))
            results[name] = dict(epoch=n, extra=include, weights=token,
                                 **calibrate(net, samples["valid"], rows["valid"]))
            print(name, n, results[name]["cuts"]["strict"]["accurate"], flush=True)
    return freeze(out/"index.json", dict(plan=plan, methods=results,
                                         deploy=False, field_evidence=False, acceptance=False))


def restore(patches, target, pin, method, device):
    folder = target / "多站重训"
    index = json.loads(read(folder/"index.json", pin))
    spec = json.loads(read(folder/"plan.json", index["plan"]))
    check(spec["folds"] == FOLDS and spec["code"] == sha256(Path(__file__).read_bytes()).hexdigest())
    check(all(not t["deploy"] and not t["acceptance"] and not t["field_evidence"] for t in (spec, index)))
    record = index["methods"][method]
    net = model.Refiner("contrast")
    source = (patches/"专项训练" if method == "contrast" else folder) / method
    token = record["weights"]
    base.head.restore(net, read(base.head.snapshot_path(source, token), token))
    return net.eval().to(device), record


def predict(root, previous, horizon, older, patches, target, pin):
    torch.set_num_threads(4)
    folder = target / "多站重训"
    index = json.loads(read(folder/"index.json", pin))
    rows, samples = base.inputs(root, previous, horizon, older, patches, ("valid", "replay"), "mps")
    _, _, paths = base.data.region.sources(root, previous, horizon, older)
    forecasts = {}
    for name in index["methods"]:
        net, record = restore(patches, target, pin, name, "mps")
        check(calibrate(net, samples["valid"], rows["valid"])["validation"] == record["validation"])
        answers = model.infer(net, *samples["replay"], "mps")
        check(answers.keys() <= paths["replay"].keys())
        frames = {k: answers.get(k) for k in paths["replay"]}
        forecasts[name] = freeze(folder/(name+".json"), dict(
            source=pin, name=name, rows=frames, cuts=record["cuts"], acceptance=False,
            field_evidence=False, deploy=False))
    return freeze(folder/"predictions.json", dict(index=pin, methods=forecasts,
                                                  acceptance=False, field_evidence=False, deploy=False))


if __name__ == "__main__":
    os.umask(0o077)
    check(sys.argv[1] in ("train", "infer"))
    action = run if sys.argv[1] == "train" else predict
    print(action(*map(Path, sys.argv[2:8]), sys.argv[8]))
