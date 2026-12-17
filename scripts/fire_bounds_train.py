"""One-device training and site-held calibration. No test dataset is opened here."""

import argparse
from pathlib import Path
import time

import cv2
import numpy as np
import torch

from scripts import fire_bounds_model as net
from scripts import fire_focus_train as focus
from scripts.fire_external_fetch import save
from scripts.fire_focus_model import proposal_label
from scripts.fire_focus_scan import pin, source, data
from scripts.fire_focus_crops import region, scale
from scripts.fire_onset import read, lock, require
from scripts.fire_onset_rank import iou
from scripts.fire_plume_train import ensure_split

SEED = 779023
VALID = {"bl", "mg"}
EPOCHS = 24
STEPS = 30


def inputs(root):
    train = source(root, "train")[1]
    # Mount Woodson mw / wc are separate names but adjacent towers.
    valid = [x for x in source(root, "valid")[1] if x["site"] in VALID]
    ensure_split(train, valid)
    require(
        {x["site"] for x in valid} == VALID
        and not {x["group"][:8] for x in train} & {x["group"][:8] for x in valid},
        "Unclean calibration",
    )
    return train, valid


def collect(root, dest, part, rows):
    require(part in ("train", "valid"), "Unexpected fitting source")
    allowed = {x["digest"]: x for x in rows}
    first = {}
    for row in rows:
        d = row["group"][:8]
        first[d] = min(first.get(d, float("inf")), row["stamp"] - row["t"])
    images = []
    labels = []
    records = []
    buckets = [[], [], [], []]
    for info, patches in focus.patches(root, dest, part):
        row = allowed.get(info["key"])
        if not row or patches is None or (row["t"] >= 0 and not row["box"]):
            continue
        if part == "train" and not row["box"] and row["stamp"] > first[row["group"][:8]] - 300:
            continue
        for i, (peak, pixels) in enumerate(zip(info["peaks"], patches, strict=True)):
            label = proposal_label(peak, row["box"])
            positive = label is not None and label[2] > label[0]
            if part == "train" and not positive:
                # Do not infer absence outside a partial annotation. Use the hardest pre-onset peaks.
                if row["box"] or i > 1:
                    continue
            bucket = int(row["t"] > 60) if positive else 2 + int(i != 0)
            buckets[bucket].append(len(images))
            images.append(pixels.copy())
            labels.append(label if positive else [0.0] * 4)
            records.append((row, peak))
    return np.stack(images), np.float32(labels), records, buckets


@torch.inference_mode()
def infer(model, x, device):
    model.eval()
    out = []
    for i in range(0, len(x), 96):
        prob, sides, _ = model(net.batch(x[i : i + 96], device))
        out.append(torch.cat([prob[:, None], net.decode(sides)], 1).cpu().numpy())
    return np.concatenate(out) if out else np.empty((0, 5), dtype=np.float32)


def merge(peak, pred):
    box = scale(pred[1:], region(peak["box"]), inverse=True)
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    return dict(score=float(peak["score"] + 0.8 * float(pred[0])), box=box)


def calibrate(refs, predictions):
    best = {}
    for (row, peak), p in zip(refs, predictions, strict=True):
        candidate = merge(peak, p)
        key = row["digest"]
        if candidate and (key not in best or best[key][1]["score"] < candidate["score"]):
            best[key] = (row, candidate)
    controls = [v["score"] for row, v in best.values() if row["t"] < 0]
    # No earlier frames on the calibration sites may exceed this cut.
    limit = max(controls)
    accepted = [(r, iou(v["box"], r["box"])) for r, v in best.values() if r["box"] and v["score"] > limit]
    score = sum((3 if r["t"] <= 60 else 1) * (v + int(v >= 0.5)) for r, v in accepted)
    return dict(
        limit=limit,
        prior=len(controls),
        utility=score,
        hits=sum(v >= 0.5 for r, v in accepted),
        early=sum(r["t"] <= 60 and v >= 0.5 for r, v in accepted),
        admitted=len(accepted),
    )


def checkpoint(path, obj):
    tmp = path.with_suffix(".part")
    torch.save(obj, tmp)
    tmp.replace(path)
    return data.file_sha(path)


def train(root, dest, device):
    torch.set_num_threads(1)
    cv2.setNumThreads(1)
    roster = inputs(root)
    work = dest / "fit"
    work.mkdir(exist_ok=True)
    recipe = dict(
        code=data.file_sha(Path(__file__)),
        net=data.file_sha(Path(net.__file__)),
        inputs={k: pin(read(dest / k / "ready.json")) for k in ("train", "valid")},
        records=[pin(r) for r in roster],
        seed=SEED,
        epochs=EPOCHS,
        steps=STEPS,
        torch=str(torch.__version__),
        device=device,
    )
    lock(work / "recipe.json", recipe)
    run = pin(recipe)
    if (work / "frozen.json").exists():
        require(read(work / "frozen.json")["run"] == run, "Wrong frozen model")
        return
    x, y, _, buckets = collect(root, dest, "train", roster[0])
    valid, _, refs, _ = collect(root, dest, "valid", roster[1])
    counts = list(map(len, buckets))
    require(min(counts) > 0 and len(valid) > 0, "Empty fitting fold")
    lock(work / "counts.json", dict(buckets=counts, valid=len(valid)))
    print("Patch counts", counts, len(valid), flush=True)
    torch.manual_seed(SEED)
    model = net.Bounds().to(device)
    optim = torch.optim.AdamW(model.parameters(), lr=0.0018, weight_decay=0.001)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optim, EPOCHS * STEPS, eta_min=0.00008)
    best = None
    start = 0
    if (work / "status.json").exists():
        status = read(work / "status.json")
        path = work / status["checkpoint"]
        require(status["run"] == run and data.file_sha(path) == status["sha"], "Wrong checkpoint")
        obj = torch.load(path, map_location="cpu", weights_only=True)
        model.load_state_dict(obj["net"])
        optim.load_state_dict(obj["optim"])
        scheduler.load_state_dict(obj["scheduler"])
        start = obj["epoch"]
        best = status["best"]
    for epoch in range(start + 1, EPOCHS + 1):
        start_at = time.monotonic()
        torch.manual_seed(SEED + epoch)
        rng = np.random.default_rng(SEED + epoch)
        model.train()
        losses = []
        for _ in range(STEPS):
            idx = np.concatenate([rng.choice(bucket, n) for bucket, n in zip(buckets, (16, 16, 20, 12))])
            bx, by = net.transform(x[idx], y[idx], rng)
            z = net.batch(bx, device)
            aug = torch.from_numpy(rng.uniform(0.75, 1.25, (len(z), 2, 1, 1)).astype(np.float32)).to(device)
            z = torch.cat([z[:, :3] * aug[:, :1], z[:, 3:] * aug[:, 1:]], 1)
            loss = net.losses(model(z), torch.from_numpy(by).to(device))
            optim.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 4)
            optim.step()
            scheduler.step()
            losses.append(loss.detach())
        metrics = calibrate(refs, infer(model, valid, device))
        avg = torch.stack(losses).mean().item()
        require(np.isfinite(avg), "Non-finite objective")
        if best is None or metrics["utility"] > best["metrics"]["utility"]:
            target = work / f"best-{epoch}.pt"
            best = dict(
                run=run,
                epoch=epoch,
                metrics=metrics,
                weights=target.name,
                sha=checkpoint(target, model.state_dict()),
            )
        last = work / f"last-{epoch % 2}.pt"
        digest = checkpoint(
            last,
            dict(
                epoch=epoch,
                net=model.state_dict(),
                optim=optim.state_dict(),
                scheduler=scheduler.state_dict(),
            ),
        )
        status = dict(
            run=run,
            epoch=epoch,
            loss=avg,
            metrics=metrics,
            checkpoint=last.name,
            sha=digest,
            best=best,
            seconds=time.monotonic() - start_at,
        )
        save(work / f"epoch-{epoch}.json", status)
        save(work / "status.json", status)
        print(
            epoch,
            round(avg, 3),
            metrics["early"],
            metrics["hits"],
            round(metrics["limit"], 2),
            "best",
            best["epoch"],
            "elapsed",
            round(status["seconds"], 2),
            flush=True,
        )
    lock(work / "frozen.json", best)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("dest", type=Path)
    cli.add_argument("--device", default="mps", choices=("mps", "cpu"))
    args = cli.parse_args()
    train(args.root, args.dest, args.device)
