"""Train a small location head on frozen, single-camera-exposure features."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from time import monotonic

import numpy as np
from safetensors.torch import load, save
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_still_features as features, fire_plume_model as boxmodel
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_plume_train import calibrate, ensure_split

SEED = 617301
EPOCHS = 20
BATCH = 12
BASE_LR = 0.002
HEIGHT, WIDTH = features.HEIGHT // 16, features.WIDTH // 16


def block(cin, cout, k):
    return nn.Sequential(
        nn.Conv2d(cin, cout, k, padding=k // 2, bias=False),
        nn.GroupNorm(8, cout),
        nn.SiLU(),
    )


class Locator(nn.Module):
    """One frame, stride 16 and stride 32. Every cell can propose a local box."""

    def __init__(self):
        super().__init__()
        self.fine = block(256, 48, 1)
        self.deep = block(512, 48, 1)
        self.head = nn.Sequential(
            block(96, 64, 3), nn.Dropout2d(0.1), block(64, 48, 3), nn.Conv2d(48, 5, 1)
        )
        with torch.no_grad():
            self.head[-1].bias.copy_(torch.tensor([-4.0, 0.0, 0.0, -0.6, -0.6]))
            self.head[-1].weight[1:3].mul_(0.05)

    def forward(self, x, y):
        local = self.fine(F.normalize(x, dim=1) * 16)
        scene = self.deep(F.normalize(y, dim=1) * math.sqrt(512))
        h = self.head(
            torch.cat(
                (
                    local,
                    F.interpolate(
                        scene, scale_factor=2, mode="bilinear", align_corners=False
                    ),
                ),
                1,
            )
        )
        return torch.cat((h[:, :1], 0.45 * torch.tanh(h[:, 1:3]), h[:, 3:]), dim=1)


def object_at(folder, name):
    path = folder / name
    check(not path.is_symlink() and path.is_file())
    return json.loads(path.read_bytes())


def assets(cache, split):
    private_folder(cache)
    plan = object_at(cache, "plan.json")
    check(
        plan["encoder"] == features.source.PIN
        and plan["code"] == sha256(Path(features.__file__).read_bytes()).hexdigest()
    )
    folder = cache / split
    private_folder(folder)
    index = object_at(folder, "index.json")
    check(index["plan"] == digest(plan) and index["id"] == digest(index["files"]))
    keys = plan["parts"][split]
    check(
        [k for ref in index["files"] for k in ref["inputs"]]
        == keys
        == sorted(set(keys))
    )
    return folder, keys, index


def chunks(info):
    folder, keys, index = info
    for n, ref in enumerate(index["files"]):
        start = n * features.BATCH
        ids = ref["inputs"]
        check(
            ref["plan"] == index["plan"] and ids == keys[start : start + features.BATCH]
        )
        yield (
            ids,
            features.cache_read(folder / f"{start:05d}.npz", ref["digest"], len(ids)),
        )


def eligible(rows, history):
    """Nominal backgrounds must predate the earliest same-day onset across all views."""
    first = {}
    for row in history:
        day = row["event"]
        origin = row["stamp"] - row["t"]
        first[day] = min(origin, first.get(day, origin))
    return [
        i
        for i, row in enumerate(rows)
        if row["box"] or row["stamp"] <= first[row["event"]] - 300
    ]


def memory(info, root, split):
    check(split in ("train", "valid"))
    rows = features.fit_rows(root, split)
    refs = {r["digest"]: r for r in rows}
    keys = info[1]
    check(len(keys) == len(rows) and set(keys) == set(refs))
    fine = np.empty((len(keys), 256, HEIGHT, WIDTH), np.float16)
    deep = np.empty((len(keys), 512, HEIGHT // 2, WIDTH // 2), np.float16)
    pos = 0
    for ids, (a, b) in chunks(info):
        fine[pos : pos + len(ids)] = a
        deep[pos : pos + len(ids)] = b
        pos += len(ids)
    check(pos == len(keys))
    ordered = [refs[k] for k in keys]
    keep = eligible(ordered, features.manifest(root / "烟羽专用训练/history", split))
    return [ordered[i] for i in keep], fine[keep], deep[keep]


def batch(data, select, device, mirror=False):
    rows, fine, deep = data
    x, y = [
        torch.from_numpy(a[select]).to(device, dtype=torch.float32)
        for a in (fine, deep)
    ]
    targets = []
    for i in select:
        box = rows[i]["box"]
        if not box:
            targets.append([0, 0, 0, 0])
        else:
            left, top, right, bottom = box
            targets.append([1 - right, top, 1 - left, bottom] if mirror else box)
    truth = (
        torch.tensor(targets, device=device, dtype=torch.float32)
        * torch.tensor([WIDTH, HEIGHT, WIDTH, HEIGHT], device=device)
        * boxmodel.STEP
    )
    return (x.flip(3), y.flip(3), truth) if mirror else (x, y, truth)


def weights(net, optim):
    result = {
        "model." + k: v.detach().cpu().contiguous() for k, v in net.state_dict().items()
    }
    for k, p in net.named_parameters():
        for name, v in optim.state[p].items():
            result["adam." + name + "." + k] = v.detach().cpu().contiguous()
    return save(dict(sorted(result.items())))


def restore(net, blob, optim=None):
    data = load(blob)
    net.load_state_dict(
        {k[6:]: v for k, v in data.items() if k.startswith("model.")}, strict=True
    )
    if optim is not None:
        for name, p in net.named_parameters():
            for key in ("step", "exp_avg", "exp_avg_sq"):
                x = data["adam." + key + "." + name]
                optim.state[p][key] = x if key == "step" else x.to(p.device)


@torch.inference_mode()
def validate(net, valid, device):
    net.eval()
    predictions = []
    for i in range(0, len(valid[0]), BATCH):
        a, b, _ = batch(valid, list(range(i, min(i + BATCH, len(valid[0])))), device)
        predictions.extend(boxmodel.peaks(net(a, b)))
    return calibrate(valid[0], predictions)


def plan(cache, device):
    return dict(
        splits={s: digest(assets(cache, s)[2]) for s in ("train", "valid")},
        epochs=EPOCHS,
        seed=SEED,
        device=device,
        batch=BATCH,
        lr=BASE_LR,
        gate="above_max_valid_control",
        background="at_least_300s_before_earliest_onset_same_day",
        selection="validation_utility_then_earlier",
        torch=str(torch.__version__),
        numpy=np.__version__,
        code={
            Path(f).name: sha256(Path(f).read_bytes()).hexdigest()
            for f in (
                __file__,
                features.__file__,
                boxmodel.__file__,
                Path(__file__).with_name("fire_plume_train.py"),
            )
        },
        training_only=True,
        field_evidence=False,
        acceptance=False,
    )


def snapshot_path(out, pin):
    check(
        isinstance(pin, str)
        and len(pin) == 64
        and all(c in "0123456789abcdef" for c in pin)
    )
    path = out / (pin + ".safetensors")
    check(not path.is_symlink())
    return path


def train(root, cache, out, device, *, through=EPOCHS):
    check(type(through) is int and 1 <= through <= EPOCHS)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    torch.set_num_threads(4)
    torch.manual_seed(SEED)
    task = freeze(out / "plan.json", plan(cache, device))
    data, valid = [memory(assets(cache, s), root, s) for s in ("train", "valid")]
    ensure_split(data[0], valid[0])
    net = Locator().to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=BASE_LR, weight_decay=0.01)
    train_indices = np.array(
        [
            i
            for i, r in enumerate(data[0])
            for _ in range(3 if r["box"] and r["t"] <= 60 else 1)
        ]
    )
    history = []
    for epoch in range(1, through + 1):
        record = f"{epoch:02d}.json"
        if (out / record).is_file():
            entry = object_at(out, record)
            path = snapshot_path(out, entry["weights"])
            check(
                entry["task"] == task
                and entry["epoch"] == epoch
                and entry["previous"] == digest(history)
            )
            restore(net, read(path, entry["weights"]), opt)
        else:
            start = monotonic()
            net.train()
            torch.manual_seed(SEED + epoch)
            rng = np.random.default_rng(SEED + epoch)
            order = rng.permutation(train_indices)
            total = 0.0
            opt.param_groups[0]["lr"] = BASE_LR * (
                0.15 + 0.85 * (1 + math.cos(math.pi * (epoch - 1) / EPOCHS)) * 0.5
            )
            for i in range(0, len(order), BATCH):
                a, b, truth = batch(
                    data, order[i : i + BATCH], device, rng.random() < 0.5
                )
                opt.zero_grad(set_to_none=True)
                loss = boxmodel.objective(net(a, b), truth)
                loss.backward()
                nn.utils.clip_grad_norm_(net.parameters(), 4.0, error_if_nonfinite=True)
                opt.step()
                total += loss.detach()
            result = validate(net, valid, device)
            blob = weights(net, opt)
            pin = sha256(blob).hexdigest()
            path = snapshot_path(out, pin)
            if path.exists():
                check(not path.is_symlink() and read(path, pin) == blob)
            else:
                publish(path, blob)
            entry = dict(
                task=task,
                epoch=epoch,
                validation=result,
                previous=digest(history),
                weights=pin,
                loss=float(total),
            )
            freeze(out / record, entry)
            print(
                epoch,
                round(monotonic() - start, 1),
                round(float(total), 1),
                result["alerts"],
                result["hits"],
                result["first"],
                round(result["utility"], 2),
                flush=True,
            )
        history.append(entry)
    if through < EPOCHS:
        return digest(history)
    best = max(history, key=lambda x: x["validation"]["utility"])
    return freeze(
        out / "chosen.json",
        dict(task=task, chosen=best, history=digest(history), acceptance=False),
    )


def chosen(out, cache, device):
    task = digest(plan(cache, device))
    history = [object_at(out, f"{epoch:02d}.json") for epoch in range(1, EPOCHS + 1)]
    best = max(history, key=lambda x: x["validation"]["utility"])
    check(
        all(
            x["task"] == task
            and x["epoch"] == i
            and x["previous"] == digest(history[: i - 1])
            for i, x in enumerate(history, 1)
        )
    )
    check(
        object_at(out, "chosen.json")
        == dict(task=task, chosen=best, history=digest(history), acceptance=False)
    )
    model = Locator()
    restore(model, read(snapshot_path(out, best["weights"]), best["weights"]))
    return model.eval().to(device), best["validation"]["limit"]


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "cache", "out"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--device", choices=("mps", "cpu"), default="mps")
    parser.add_argument("--through", type=int, default=EPOCHS)
    print(train(**vars(parser.parse_args())))
