"""Train and resume paired proposal refiners. The opened replay cannot select a checkpoint."""

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

import numpy as np
import torch

from scripts import fire_patch_inputs as data, fire_patch_model as model
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

head = data.region.fit.head
INDEX = "fcf330b03a6134758d5fe582f429f0cf2911cb998fd28e6ef433d5970f8e6b9c"
RATE = .0015


def load(path, split, records, plan, pin, device):
    idx = json.loads(read(path / "index.json", pin))
    check(idx["plan"] == plan and set(idx["blocks"]) == {i for i, _, _ in data.blocks(records)})
    items = []
    storage = np.empty((idx["count"], model.CHANNELS), dtype=np.float16)
    for i, keys, n in data.blocks(records):
        raw = data.verify(path / (i+".json"), idx["blocks"][i], plan, keys, n)
        storage[len(items):len(items)+n] = np.frombuffer(raw, "<f2").reshape(n, model.CHANNELS)
        for k in keys:
            items.extend(dict(item, key=k, index=j) for j, item in enumerate(records[k]))
    check(len(items) == len(storage) and (split == "train" or not any(t["control"] for t in items)))
    return items, torch.from_numpy(storage).to(device)


def inputs(root, previous, horizon, older, target, splits, device):
    cache = target / "局部特征"
    index = json.loads(read(cache / "index.json", INDEX))
    expected = json.loads(read(cache / "plan.json", index["plan"]))
    rows, records, paths = data.prepare(root, previous, horizon, older)
    check(digest(data.recipe(rows, records, paths)) == index["plan"])
    check(not expected["acceptance"] and not expected["field_evidence"])
    return rows, {s: load(cache/s, s, records[s], index["plan"], index["splits"][s], device)
                  for s in splits}


def specification():
    return dict(archive=INDEX, seed=model.SEED, epochs=model.EPOCHS, steps=model.STEPS, lr=RATE,
                modes=list(model.MODES), device="mps", runtime=str(torch.__version__),
                sources=[sha256(Path(f).read_bytes()).hexdigest() for f in
                         (__file__, model.__file__, data.__file__, head.__file__)],
                selection="strict_plus_review_then_earliest", deploy=False, acceptance=False,
                field_evidence=False)


def epoch_fit(learner, optimizer, training, mode, epoch):
    learner.train()
    rng = np.random.default_rng(model.SEED + epoch)
    torch.manual_seed(model.SEED + epoch)
    optimizer.param_groups[0]["lr"] = RATE * (.55 + .45*math.cos(math.pi*(epoch-1)/model.EPOCHS))
    values = []
    for _ in range(model.STEPS):
        optimizer.zero_grad(set_to_none=True)
        loss = training.loss(learner, rng, mode == "contrast")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(learner.parameters(), 5.)
        optimizer.step()
        values.append(loss.detach())
    objective = torch.stack(values).mean().item()
    check(math.isfinite(objective))
    return objective


def fit(directory, pin, mode, train, valid, truth, through):
    directory.mkdir(mode=0o700, exist_ok=True)
    private_folder(directory)
    torch.manual_seed(model.SEED)
    learner = model.Refiner(mode).to("mps")
    optimizer = torch.optim.AdamW(learner.parameters(), lr=RATE, weight_decay=.01)
    log = []
    for epoch in range(1, through+1):
        path = directory / f"{epoch:02d}.json"
        if path.exists():
            entry = head.object_at(directory, path.name)
            check(entry["epoch"] == epoch and entry["previous"] == digest(log) and
                  entry["mode"] == mode and entry["plan"] == pin)
            previous = entry["weights"]
            head.restore(learner, read(head.snapshot_path(directory, previous), previous), optimizer)
        else:
            objective = epoch_fit(learner, optimizer, train, mode, epoch)
            forecast = model.infer(learner, *valid, "mps")
            value = model.calibrate(truth, forecast)
            body = head.weights(learner, optimizer)
            token = sha256(body).hexdigest()
            dest = head.snapshot_path(directory, token)
            if dest.exists():
                read(dest, token)
            else:
                publish(dest, body)
            entry = dict(epoch=epoch, previous=digest(log), plan=pin, weights=token,
                         mode=mode, loss=objective, calibration=value, valid=digest(forecast))
            freeze(path, entry)
            print(mode, epoch, round(objective, 3), [v["accurate"] for v in value["cuts"].values()], flush=True)
        log.append(entry)
    return max(log, key=lambda r: r["calibration"]["value"])


def train(root, previous, horizon, older, target, through=model.EPOCHS):
    check(1 <= through <= model.EPOCHS)
    torch.set_num_threads(4)
    out = target / "专项训练"
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    spec = specification()
    pin = freeze(out / "plan.json", spec)
    rows, records = inputs(root, previous, horizon, older, target, ("train", "valid"), "mps")
    train = model.Training(rows["train"], *records["train"], "mps")
    check(train.counts["paired"] == 298)
    print(train.counts, flush=True)
    results = {mode: fit(out/mode, pin, mode, train, records["valid"], rows["valid"], through)
               for mode in model.MODES}
    if through < model.EPOCHS:
        return digest(results)
    return freeze(out / "chosen.json", dict(plan=pin, results=results, samples=train.counts,
                                             acceptance=False, field_evidence=False, deploy=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(train(*map(Path, sys.argv[1:6]), *map(int, sys.argv[6:])))
