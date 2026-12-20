"""Train on early plumes with a frozen later view and a same-site background. Offline only."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from io import BytesIO

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from scripts import fire_plume_quality_fit as base
from scripts.fire_plume_quality_assess import MODEL
from scripts.fire_refine_data import checked, checksum, code, read, require, seal
from scripts.fire_site_report import earliest, source

ARMS = ("continued", "guided")
EPOCHS = 12
SEED = 54361
networks = base.detector


def triplets(rows):
    """Training indices only. A background is an unmarked proxy at least 5 min before onset."""
    require(rows and all(r["split"] == "train" for r in rows))
    zero = earliest(rows)
    views = defaultdict(list)
    counts = Counter((r["site"], r["group"], r["stamp"]) for r in rows)
    for i, r in enumerate(rows):
        key = (r["event"], r["site"], r["group"], tuple(r["size"]))
        views[key].append(i)
    result = {}
    for key, ids in views.items():
        start = zero[key[0]]
        prior = [
            j
            for j in ids
            if not rows[j]["box"] and 300 <= start - rows[j]["stamp"] <= 900
        ]
        if not prior:
            continue
        prev = max(prior, key=lambda j: rows[j]["stamp"])
        for i in ids:
            now = rows[i]
            a = now["box"]
            if not a or not 0 <= now["stamp"] - start <= 60:
                continue
            after = [
                j
                for j in ids
                if 54 <= rows[j]["stamp"] - now["stamp"] <= 66 and rows[j]["box"]
            ]
            if len(after) != 1:
                continue
            late = after[0]
            if any(
                counts[(key[1], key[2], rows[j]["stamp"])] != 1 for j in (prev, i, late)
            ):
                continue
            b = rows[late]["box"]
            if (
                all(max(a[k], b[k]) < min(a[k + 2], b[k + 2]) for k in (0, 1))
                and len({rows[j]["digest"] for j in (prev, i, late)}) == 3
            ):
                result[i] = (prev, late)
    return result


def separate(groups):
    for key in ("event", "site", "digest"):
        seen = set()
        for group in groups:
            keys = {r[key] for r in group}
            require(keys and seen.isdisjoint(keys))
            seen.update(keys)


def vector(fused, truth):
    # Sample the annotated core, never the predicted peak or the late box at inference.
    n, _, h, w = fused.shape
    _, cx, cy, bw, bh = truth.reshape(n, 5, 1).unbind(1)

    def density(center, extent, side):
        x = torch.arange(side, device=fused.device, dtype=fused.dtype) + 0.5
        delta = (x - center * side) / (extent * side * 0.2).clamp_min(0.8)
        return (-0.5 * delta.square()).softmax(dim=1)

    weights = density(cy, bh, h).unsqueeze(-1) * density(cx, bw, w).unsqueeze(-2)
    return F.normalize((fused * weights.unsqueeze(1)).sum((-1, -2)), dim=-1)


def features(net, x):
    p = net.stem(x)
    q = net.medium(p)
    r = net.large(q)
    u = net.mid(torch.cat([q, F.interpolate(r, scale_factor=2, mode="nearest")], dim=1))
    return net.fuse(
        torch.cat([p, F.interpolate(u, scale_factor=2, mode="nearest")], dim=1)
    )


def region(box, paired, flip):
    x, y = np.minimum(box[:2], paired[:2]) * [base.W, base.H]
    r, b = np.maximum(box[2:], paired[2:]) * [base.W, base.H]
    side = max(base.SIDE, int(np.ceil(max(r - x, b - y))) + 2)
    require(side <= min(base.H, base.W))
    ox = int(np.clip((x + r - side) / 2, 0, base.W - side))
    oy = int(np.clip((y + b - side) / 2, 0, base.H - side))
    return ox, oy, side, flip


@torch.no_grad()
def references(net, rows, store, pairs, device):
    """Only called on the training split. Never update teacher batch statistics."""
    require(not net.training and pairs == triplets(rows))
    frames, available, _ = store
    ids = list(pairs)
    bank = {}
    for start in range(0, len(ids), 8):
        items = ids[start : start + 8]
        images, modes, truth = [], [], []
        for i in items:
            j, k = pairs[i]
            current, late = rows[i]["box"], rows[k]["box"]
            view = region(current, late, False)
            for z, box in ((j, current), (k, late)):
                images.append(base.crop(frames[z], *view))
                modes.append(available[z])
                truth.append(base.label(box, *view))
        ft = features(
            net,
            networks.encode(
                torch.from_numpy(np.stack(images)).to(device),
                torch.tensor(modes, device=device),
            ),
        )
        v = (
            vector(
                ft, torch.tensor(np.asarray(truth), dtype=torch.float32, device=device)
            )
            .cpu()
            .reshape(len(items), 2, -1)
        )
        bank.update(zip(items, v, strict=True))
    return bank


def guidance(current, bank, weight):
    # Weak appearance at t should look more like the same smoke at t+1 than the earlier scenery.
    bg, late = bank.detach().unbind(1)
    match = (current * late).sum(1)
    prior = (current * bg).sum(1)
    return (
        weight * (1 - match + F.softplus(8 * (prior - match + 0.15)) / 4)
    ).sum() / sum(base.COUNTS[:2])


def hints(bank, rows, plan):
    # Equal aggregate weight per event across the planned updates, including repeated draws.
    counts = Counter(rows[i]["event"] for i in plan.reshape(-1) if i in bank)
    require(counts and set(bank).issubset(plan.reshape(-1)))
    scale = sum(base.COUNTS[:2]) * len(plan) * len(plan[0]) / len(counts)
    empty = torch.zeros_like(next(iter(bank.values())))
    return {
        i: (bank.get(i, empty), scale / counts[rows[i]["event"]] if i in bank else 0.0)
        for i in set(plan.reshape(-1))
    }


def update(net, tensors, device, guidance_rows):
    x, available, truth = (v.to(device) for v in tensors)
    z = features(net, networks.encode(x, available))
    loss = networks.loss(torch.cat((net.center(z), net.shape(z)), dim=1), truth)
    if guidance_rows:
        # base.batch alternates a marked crop and a negative crop for every index.
        targets, weights = zip(*guidance_rows, strict=True)
        loss = loss + 0.65 * guidance(
            vector(z[::2], truth[::2]),
            torch.stack(targets).to(device),
            torch.tensor(weights, dtype=torch.float32, device=device),
        )
    return loss


def protocol():
    return dict(
        base=MODEL,
        config=base.protocol(),
        code=code("fire_plume_teacher"),
        epochs=EPOCHS,
        seed=SEED,
        arms=list(ARMS),
        select="fixed last epoch",
        development_only=True,
    )


def fit(
    output, data, valid, indices, rows, plan, table, initial, pin, plan_pin, arm, device
):
    folder = output / arm
    folder.mkdir(exist_ok=True)
    net, _ = base.restore(initial, MODEL)
    net.to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=0.00015, weight_decay=0.003)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        opt, EPOCHS * base.STEPS, eta_min=0.00002
    )
    state = base.resume(folder, pin, arm)
    history = []
    if state is not None:
        require(state["plan"] == plan_pin)
        history = state["history"]
        net.load_state_dict(state["model"])
        opt.load_state_dict(state["optimizer"])
        scheduler.load_state_dict(state["scheduler"])
    for epoch in range(len(history) + 1, EPOCHS + 1):
        net.train()
        rng = np.random.default_rng(SEED + epoch)
        vals = []
        for ids in plan[epoch - 1]:
            batch = base.batch(rows, *data, indices, ids, rng)
            require(
                torch.all(batch[2][::2, 0] == 1) and torch.all(batch[2][1::2, 0] == 0)
            )
            opt.zero_grad(set_to_none=True)
            loss = update(
                net, batch, device, [table[i] for i in ids] if arm == "guided" else None
            )
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 8.0)
            opt.step()
            scheduler.step()
            vals.append(loss.detach())
        value = torch.stack(vals).mean().item()
        require(np.isfinite(value))
        row = dict(epoch=epoch, loss=value)
        if epoch % 3 == 0:
            path = folder / f"{epoch}.pt"
            base.save_state(path, {k: t.cpu() for k, t in net.state_dict().items()})
            row["model"] = checksum(path.read_bytes())
        if epoch == EPOCHS:
            row["validation"] = base.controls(net, valid, device)
        history.append(row)
        base.commit_epoch(
            folder,
            epoch,
            dict(
                protocol=pin,
                arm=arm,
                plan=plan_pin,
                history=history,
                model=net.state_dict(),
                optimizer=opt.state_dict(),
                scheduler=scheduler.state_dict(),
            ),
        )
        print(arm, epoch, round(value, 4), flush=True)
    return seal(
        folder / "selected.json",
        dict(arm=arm, policy=pin, plan=plan_pin, history=history),
    )


def schedule(rows):
    pools = base.pools(rows)
    plan = base.schedule(pools[0])[:EPOCHS]
    require({i for i, r in enumerate(rows) if r["box"]} == set(plan.reshape(-1)))
    return pools, plan


def train(args, output):
    device = "mps"
    output.mkdir(exist_ok=True)
    pin = seal(output / "protocol.json", protocol())
    labels = source(args[0])
    rows = labels["train"]
    separate([rows, labels["valid"], labels["timeline"]])
    pairs = triplets(rows)
    indices, plan = schedule(rows)
    record = dict(
        teacher=MODEL,
        policy=pin,
        samples=plan.tolist(),
        pairs=[[i, *p] for i, p in pairs.items()],
        sites=len({rows[i]["site"] for i in pairs}),
        events=len({rows[i]["event"] for i in pairs}),
    )
    plan_pin = seal(output / "schedule.json", record)
    print("paired", len(pairs), record["events"], record["sites"], flush=True)
    local = (*args[:-1], output)
    inputs = base.load(local, "train", rows)
    validation = (labels["valid"], *base.load(local, "valid", labels["valid"])[:2])
    teacher, _ = base.restore(args[-1], MODEL)
    teacher.requires_grad_(False).to(device)
    table = hints(references(teacher, rows, inputs, pairs, device), rows, plan)
    result = {
        arm: fit(
            output,
            inputs,
            validation,
            indices,
            rows,
            plan,
            table,
            args[-1],
            pin,
            plan_pin,
            arm,
            device,
        )
        for arm in ARMS
    }
    return seal(
        output / "models.json", dict(arms=result, protocol=pin, schedule=plan_pin)
    )


def restore(output, pin, arm):
    record = read(output, "models", pin)
    require(arm in ARMS and read(output, "protocol", record["protocol"]) == protocol())
    plan = read(output, "schedule", record["schedule"])
    require(plan["policy"] == record["protocol"] and plan["teacher"] == MODEL)
    folder = output / arm
    card = read(folder, "selected", record["arms"][arm])
    require(
        card["arm"] == arm
        and card["plan"] == record["schedule"]
        and card["policy"] == record["protocol"]
    )
    require([r["epoch"] for r in card["history"]] == list(range(1, EPOCHS + 1)))
    step = card["history"][-1]
    net = networks.extend(networks.base.model("cpu"))
    raw = checked(folder / f"{EPOCHS}.pt", step["model"])
    net.load_state_dict(torch.load(BytesIO(raw), weights_only=True, map_location="cpu"))
    return net.eval(), step["validation"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    base.data.paths(parser)
    parser.add_argument("dest", type=Path)
    *args, output = vars(parser.parse_args()).values()
    torch.manual_seed(SEED)
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    print("models", train(args, output))
