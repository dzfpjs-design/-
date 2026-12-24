"""Attenuate paired, registered feature crops in training only. No incident access."""

import argparse
from collections import Counter
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_plume_full_view as full, fire_plume_registration as registration
from scripts.fire_refine_data import checked, checksum, code, read, require, seal

teacher = full.previous
base = full.base
ARMS = ("paired", "attenuated")
LEVELS = (0.4, 0.55, 0.7)
EPOCHS = full.EPOCHS
CORNERS = np.array([[0, 0], [base.W - 1, 0], [0, base.H - 1], [base.W - 1, base.H - 1]])


def policy():
    return dict(
        source=teacher.protocol(),
        code=code("fire_plume_faint", "fire_plume_full_view", "fire_plume_registration"),
        arms=list(ARMS), levels=list(LEVELS), max_shift=1, epochs=EPOCHS,
        acceptance=False, field_evidence=False,
    )


def stable(a, b):
    """Avoid reinterpolating the smoke target or creating label-shaped boundaries."""
    matrix, _ = registration.estimate(
        cv2.pyrDown(a[:, :, 0]), cv2.pyrDown(b[:, :, 0])
    )
    if matrix is None:
        return False
    delta = CORNERS @ matrix[:, :2].T + matrix[:, 2] - CORNERS
    return bool(np.linalg.norm(delta, axis=1).max() <= 1)


def partners(rows, images, available):
    require(len(rows) == len(images) == len(available))
    pairs, _ = full.pairs(rows, available)
    times = Counter((r["site"], r["group"], r["stamp"]) for r in rows)
    seen = Counter(r["digest"] for r in rows)
    table = {}
    for i, j in pairs:
        a, b = rows[i], rows[j]
        if not stable(images[i], images[j]):
            continue
        ids = [
            k for k, r in enumerate(rows)
            if available[k] and not r["box"]
            and all(r[key] == a[key] for key in ("event", "site", "group", "size"))
            and 180 <= b["stamp"] - r["stamp"] <= 600
            and times[r["site"], r["group"], r["stamp"]] == seen[r["digest"]] == 1
        ]
        for k in sorted(ids, key=lambda k: rows[k]["stamp"], reverse=True):
            if stable(images[i], images[k]) and stable(images[j], images[k]):
                table[i] = (j, k)
                break
    return table


def mix(first, other, alpha):
    require(first.shape == other.shape and first.dtype == other.dtype == np.uint8)
    require(alpha in (*LEVELS, 1.0))
    if alpha == 1.0:
        return first
    # Blend the complete eight-channel tensor identically on both classes.
    return cv2.addWeighted(first, alpha, other, 1 - alpha, 0)


def paired_batch(batch, arm, rows, images, table, ids, rng):
    require(arm in ARMS)
    x, available, truth = batch
    used = 0
    for pos, i in enumerate(ids):
        if i not in table or rng.random() >= 0.5:
            continue
        j, k = table[i]
        flip = bool(rng.integers(2))
        box = rows[i]["box"]
        window = (*base.origin(box, rng), flip)
        a, b, c = [base.crop(images[v], *window) for v in (i, j, k)]
        level = float(rng.choice(LEVELS))
        alpha = 1.0 if arm == "paired" else level
        m = pos * 2
        require(truth[m, 0] == 1 and truth[m + 1, 0] == 0)
        x[m] = torch.from_numpy(mix(a, c, alpha))
        x[m + 1] = torch.from_numpy(mix(b, c, alpha))
        available[m:m + 2] = True
        truth[m] = torch.tensor(base.label(box, *window), dtype=truth.dtype)
        used += 1
    return used


def fit(output, arm, pin, schedule, initial, inputs, valid, rows, table, indices, plan):
    folder = output / arm
    folder.mkdir(exist_ok=True)
    net, _ = base.restore(initial, teacher.MODEL)
    net.to("mps")
    opt = torch.optim.AdamW(net.parameters(), lr=0.00015, weight_decay=0.003)
    rate = torch.optim.lr_scheduler.CosineAnnealingLR(opt, EPOCHS * base.STEPS, eta_min=0.00002)
    state = base.resume(folder, pin, arm)
    history = []
    if state is not None:
        require(state["plan"] == schedule)
        net.load_state_dict(state["model"])
        opt.load_state_dict(state["optimizer"])
        rate.load_state_dict(state["scheduler"])
        history = state["history"]
    for epoch in range(len(history) + 1, EPOCHS + 1):
        net.train()
        rng = np.random.default_rng(teacher.SEED + epoch)
        extra = np.random.default_rng(teacher.SEED + 1000 + epoch)
        losses = []
        used = 0
        for ids in plan[epoch - 1]:
            batch = base.batch(rows, *inputs, indices, ids, rng)
            used += paired_batch(batch, arm, rows, inputs[0], table, ids, extra)
            opt.zero_grad(set_to_none=True)
            loss = teacher.update(net, batch, "mps", None)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 8.0, error_if_nonfinite=True)
            opt.step()
            rate.step()
            losses.append(loss.detach())
        value = torch.stack(losses).mean().item()
        require(np.isfinite(value) and used > 0)
        record = dict(epoch=epoch, loss=value, pairs=used)
        if epoch % 3 == 0:
            path = folder / f"{epoch}.pt"
            base.save_state(path, {k: v.cpu() for k, v in net.state_dict().items()})
            record["model"] = checksum(path.read_bytes())
        if epoch == EPOCHS:
            record["validation"] = base.controls(net, valid, "mps")
        history.append(record)
        base.commit_epoch(folder, epoch, dict(
            protocol=pin, arm=arm, plan=schedule, history=history, model=net.state_dict(),
            optimizer=opt.state_dict(), scheduler=rate.state_dict(),
        ))
        print(arm, epoch, used, round(value, 5), flush=True)
    return seal(folder / "selected.json", dict(
        arm=arm, policy=pin, plan=schedule, history=history,
    ))


def train(args, output):
    pin = seal(output / "protocol.json", policy())
    labels = teacher.source(args[0])
    rows = labels["train"]
    teacher.separate([rows, labels["valid"], labels["timeline"]])
    local = (*args[:-1], output)
    inputs = base.load(local, "train", rows)
    valid = (labels["valid"], *base.load(local, "valid", labels["valid"])[:2])
    table = partners(rows, *inputs[:2])
    require(table)
    indices, plan = teacher.schedule(rows)
    schedule = seal(output / "schedule.json", dict(
        policy=pin, samples=plan.tolist(), sets=[[i, *pair] for i, pair in sorted(table.items())],
        source=[[r["digest"], r["group"], r["stamp"], r["box"]] for r in rows],
    ))
    print("training triplets", len(table), flush=True)
    results = {arm: fit(output, arm, pin, schedule, args[-1], inputs, valid, rows,
                        table, indices, plan) for arm in ARMS}
    return seal(output / "models.json", dict(protocol=pin, schedule=schedule, arms=results))


def restore(output, pin, arm):
    models = read(output, "models", pin)
    require(arm in ARMS and set(models["arms"]) == set(ARMS))
    require(read(output, "protocol", models["protocol"]) == policy())
    require(read(output, "schedule", models["schedule"])["policy"] == models["protocol"])
    folder = output / arm
    card = read(folder, "selected", models["arms"][arm])
    require(card["arm"] == arm and card["plan"] == models["schedule"]
            and card["policy"] == models["protocol"])
    require([r["epoch"] for r in card["history"]] == list(range(1, EPOCHS + 1)))
    step = card["history"][-1]
    net = full.networks.extend(full.networks.base.model("cpu"))
    raw = checked(folder / f"{EPOCHS}.pt", step["model"])
    net.load_state_dict(torch.load(BytesIO(raw), weights_only=True, map_location="cpu"))
    return net.eval(), step["validation"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    base.data.paths(parser)
    parser.add_argument("dest", type=Path)
    *inputs, out = vars(parser.parse_args()).values()
    cv2.setNumThreads(1)
    torch.manual_seed(teacher.SEED)
    torch.set_num_threads(4)
    print("models", train(inputs, out), flush=True)
