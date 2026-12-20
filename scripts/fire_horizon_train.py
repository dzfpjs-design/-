"""Fit a frozen-encoder localization head with out-of-station public false positives."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path

import numpy as np
import torch

from scripts import fire_horizon_data as data
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_onset_rank import iou

head = data.head
PLAN = "340a9b01fd229a3de74db93baf639ad39149e615d5ffa374be9b3a07720626da"
INDEX = {
    "train": "47906dfcb45edf639678c60017a0c884f1c515f8c09d5c578bb27aaba5d1278b",
    "valid": "576f7f803882248fb83e300a0c58d1e14da5998ee2ee626a0659960ced45b058",
}


def calibration(rows, predictions):
    """Unknown onset times never earn the early-smoke bonus."""
    pairs = list(zip(rows, predictions, strict=True))
    check(all(math.isfinite(p["score"]) for _, p in pairs))
    old = max(p["score"] for r, p in pairs if not r["box"] and not r["supplement"])
    new = max(p["score"] for r, p in pairs if not r["box"] and r["supplement"])
    threshold = max(old, new)
    hits = [
        (r, iou(r["box"], p["box"]))
        for r, p in pairs
        if r["box"] and p["score"] > threshold
    ]
    return dict(
        limit=threshold,
        background=old,
        external=new,
        prompt=len(hits),
        precise=sum(v >= 0.50 for _, v in hits),
        early=sum(v >= 0.50 and r["early"] for r, v in hits),
        utility=sum(
            (2 if r["early"] else 1) * (v + 0.5 * (v >= 0.5) - 0.25 * (v < 0.1))
            for r, v in hits
        ),
    )


@torch.inference_mode()
def validate(model, valid):
    model.eval()
    outputs = []
    for i in range(0, len(valid[0]), head.BATCH):
        idx = list(range(i, min(i + head.BATCH, len(valid[0]))))
        a, b, _ = head.batch(valid, idx, "mps")
        outputs.extend(head.boxmodel.peaks(model(a, b)))
    return calibration(valid[0], outputs)


def specification():
    return dict(
        archive=PLAN,
        features=INDEX,
        device="mps",
        numpy=np.__version__,
        torch=str(torch.__version__),
        seed=head.SEED,
        epochs=head.EPOCHS,
        batch=head.BATCH,
        base_lr=head.BASE_LR,
        weight=dict(early=3, additional=2, other=1),
        gate="above_both_background_maxima",
        selection="highest_calibration_utility_then_earliest",
        software={
            Path(k).name: sha256(Path(k).read_bytes()).hexdigest()
            for k in [
                __file__,
                data.__file__,
                head.__file__,
                head.boxmodel.__file__,
                data.features.__file__,
            ]
        },
        acceptance=False,
        field_evidence=False,
        deploy=False,
    )


def selection(task, history):
    check(len(history) == head.EPOCHS)
    for n, entry in enumerate(history):
        check(
            entry["previous"] == digest(history[:n])
            and entry["task"] == task
            and entry["epoch"] == n + 1
        )
    best = max(history, key=lambda x: x["validation"]["utility"])
    return dict(
        task=task,
        best=best,
        history=digest(history),
        field_evidence=False,
        deploy=False,
        acceptance=False,
    )


def train(root, previous, folder, cache, out, through=head.EPOCHS):
    check(type(through) is int and 1 <= through <= head.EPOCHS)
    private_folder(cache)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    torch.manual_seed(head.SEED)
    torch.set_num_threads(4)
    spec = specification()
    plan = freeze(out / "plan.json", spec)
    manifest = json.loads(read(cache / "plan.json", PLAN))
    split = data.rows(root, previous, folder)
    check(
        digest(split[0]) == manifest["rows"]
        and manifest["code"] == spec["software"]["fire_horizon_data.py"]
    )
    train_set, valid = [
        data.memory(cache, s, split[0][s], PLAN, INDEX[s]) for s in ("train", "valid")
    ]
    selection_order = np.array(
        [
            i
            for i, r in enumerate(train_set[0])
            for _ in range(
                spec["weight"][
                    "early"
                    if r["early"]
                    else "additional"
                    if r["supplement"]
                    else "other"
                ]
            )
        ]
    )
    model = head.Locator().to("mps")
    opt = torch.optim.AdamW(model.parameters(), lr=head.BASE_LR, weight_decay=0.01)
    history = []
    for epoch in range(1, through + 1):
        path = out / f"{epoch:02d}.json"
        if path.exists():
            entry = head.object_at(out, path.name)
            check(
                entry["task"] == plan
                and entry["epoch"] == epoch
                and entry["previous"] == digest(history)
            )
            pin = entry["weights"]
            head.restore(model, read(head.snapshot_path(out, pin), pin), opt)
        else:
            model.train()
            torch.manual_seed(head.SEED + epoch)
            rng = np.random.default_rng(head.SEED + epoch)
            order = rng.permutation(selection_order)
            opt.param_groups[0]["lr"] = head.BASE_LR * (
                0.15 + 0.85 * (1 + math.cos(math.pi * (epoch - 1) / head.EPOCHS)) * 0.5
            )
            for start in range(0, len(order), head.BATCH):
                a, b, truth = head.batch(
                    train_set,
                    order[start : start + head.BATCH],
                    "mps",
                    rng.random() < 0.5,
                )
                opt.zero_grad(set_to_none=True)
                loss = head.boxmodel.objective(model(a, b), truth)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(
                    model.parameters(), 4.0, error_if_nonfinite=True
                )
                opt.step()
            score = validate(model, valid)
            payload = head.weights(model, opt)
            pin = sha256(payload).hexdigest()
            artifact = head.snapshot_path(out, pin)
            if artifact.exists():
                read(artifact, pin)
            else:
                publish(artifact, payload)
            entry = dict(
                task=plan,
                epoch=epoch,
                weights=pin,
                previous=digest(history),
                validation=score,
            )
            freeze(path, entry)
            print(
                epoch,
                score["prompt"],
                score["precise"],
                score["early"],
                round(score["utility"], 3),
                flush=True,
            )
        history.append(entry)
    if through == head.EPOCHS:
        return freeze(out / "chosen.json", selection(plan, history))
    return digest(history)


def selected(folder, chosen):
    result = json.loads(read(folder / "chosen.json", chosen))
    spec = specification()
    task = digest(spec)
    check(json.loads(read(folder / "plan.json", task)) == spec)
    history = [
        head.object_at(folder, f"{i:02d}.json") for i in range(1, head.EPOCHS + 1)
    ]
    check(result == selection(task, history))
    model = head.Locator()
    best = result["best"]
    head.restore(
        model, read(head.snapshot_path(folder, best["weights"]), best["weights"])
    )
    return model.eval(), best["validation"]["limit"]


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "previous", "folder", "cache", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--through", type=int, default=head.EPOCHS)
    print(train(**vars(parser.parse_args())))
