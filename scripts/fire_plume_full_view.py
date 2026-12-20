"""Full-view smoke ranking against a separate earlier image from the same fixed view.

Offline development data only. The comparison branch is a training loss. The deployed
head shape, preprocessing, decoding and number of proposals stay fixed.
"""

import argparse
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
import torch
from torch.nn import functional as F

from scripts import fire_plume_teacher as previous
from scripts.fire_refine_data import checked, checksum, code, read, require, seal

base = previous.base
networks = previous.networks
ARM = "full_view"
EPOCHS = previous.EPOCHS
STEPS = base.STEPS


def pairs(rows, available):
    """Exclude ambiguous instants, duplicates and all held-out or unaligned rows."""
    require(len(rows) == len(available) and all(r["split"] == "train" for r in rows))
    zero = previous.earliest(rows)
    times = Counter((r["site"], r["group"], r["stamp"]) for r in rows)
    digests = Counter(r["digest"] for r in rows)
    views = defaultdict(list)
    for i, (r, ok) in enumerate(zip(rows, available, strict=True)):
        if (
            ok
            and times[r["site"], r["group"], r["stamp"]] == 1
            and digests[r["digest"]] == 1
        ):
            views[r["event"], r["site"], r["group"], tuple(r["size"])].append(i)
    groups = [[], []]
    for key, ids in views.items():

        def lag(i):
            return rows[i]["stamp"] - zero[key[0]]

        past = sorted(
            (j for j in ids if not rows[j]["box"] and -900 <= lag(j) <= -300), key=lag
        )
        if not past:
            continue
        for i in ids:
            if rows[i]["box"] and 0 <= lag(i) and lag(i) - lag(past[-1]) <= 1800:
                groups[int(lag(i) > 60)].append((i, past[-1]))
    return groups


def schedule(groups):
    # One early and one later pair per step. Cycle through each pool before repeating it.
    rng = np.random.default_rng(previous.SEED)
    n = EPOCHS * STEPS
    columns = []
    for group in groups:
        require(0 < len(group) <= n)
        a = np.asarray(group, dtype=int)
        columns.append(
            np.concatenate(
                [rng.permutation(a) for _ in range((n + len(a) - 1) // len(a))]
            )[:n]
        )
    require(len(columns) == 2)
    return np.stack(columns, axis=1).reshape(EPOCHS, STEPS, 2, 2)


def competition(output, truth):
    """Train the actual product score on whole images. Untagged areas in a smoke
    image are competitors, not reliable negative labels. Stop their gradients.
    Only the earlier, unmarked frame can receive negative gradients here.
    """
    n, c, h, w = output.shape
    require(n > 0 and n % 2 == 0 and c == 6 and truth.shape == (n // 2, 4))
    a, b, r, d = truth.reshape(n // 2, 4, 1, 1).unbind(1)
    dx = (
        torch.arange(w, device=output.device, dtype=output.dtype)
        + 0.5
        - (a + r) * (w / 2)
    )
    dy = (
        torch.arange(h, device=output.device, dtype=output.dtype).view(1, h, 1)
        + 0.5
        - (b + d) * (h / 2)
    )
    bw, bh = (r - a) * w, (d - b) * h
    # Supervise only locations also trained for box regression by the existing head.
    near = (dx.abs() <= (bw * 0.22).clamp(0.76, 2.5)) & (
        dy.abs() <= (bh * 0.22).clamp(0.76, 2.5)
    )
    far = (dx.abs() > (bw * 0.75).clamp_min(3)) | (dy.abs() > (bh * 0.75).clamp_min(3))
    heat, _, _, _, _, q = output.unbind(1)
    log_score = -F.softplus(-heat) - F.softplus(-q)
    marked, prior = log_score[::2], log_score[1::2]

    def best(score, mask):
        return score.masked_fill(~mask, -1e4).flatten(1).max(dim=1).values

    target = best(marked, near)
    outside = best(marked.detach(), far)
    rival = prior.flatten(1).max(dim=1).values
    # Relative margin only. Bound the influence of potentially unlabelled sources.
    return (
        F.softplus(rival - target + 0.7) + 0.5 * F.softplus(outside - target + 0.7)
    ).mean()


def full_view(net, rows, images, batch, device):
    patches = np.stack([images[k] for pair in batch for k in pair])
    boxes = torch.tensor(
        [rows[i]["box"] for i, _ in batch], dtype=torch.float32, device=device
    )
    x = networks.encode(
        torch.from_numpy(patches).to(device),
        torch.ones(len(patches), device=device, dtype=torch.bool),
    )
    # Do not replace the crop batch-norm statistics with two pairs from the same view.
    prior = net.training
    try:
        net.eval()
        return competition(net(x), boxes)
    finally:
        net.train(prior)


def protocol():
    return dict(
        training=previous.protocol(),
        code=code("fire_plume_full_view"),
        arm=ARM,
        steps=STEPS,
        epochs=EPOCHS,
        loss_weight=0.25,
        device="mps",
        extra_pairs_per_step=2,
        acceptance=False,
        field_evidence=False,
    )


def train(args, output):
    device = "mps"
    cfg = protocol()
    pin = seal(output / "protocol.json", cfg)
    labels = previous.source(args[0])
    rows = labels["train"]
    previous.separate([rows, labels["valid"], labels["timeline"]])
    indices, plan = previous.schedule(rows)
    local = (*args[:-1], output)
    data = base.load(local, "train", rows)
    valid = (labels["valid"], *base.load(local, "valid", labels["valid"])[:2])
    groups = pairs(rows, data[1])
    extra = schedule(groups)
    print("usable pairs", list(map(len, groups)), flush=True)
    plan_pin = seal(
        output / "inputs.json",
        dict(
            protocol=pin,
            samples=plan.tolist(),
            extra=extra.tolist(),
            views=[[r["digest"], r["stamp"], r["group"]] for r in rows],
            groups=groups,
        ),
    )
    folder = output / ARM
    folder.mkdir(exist_ok=True)
    net, _ = base.restore(args[-1], previous.MODEL)
    net.to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=0.00015, weight_decay=0.003)
    rate = torch.optim.lr_scheduler.CosineAnnealingLR(
        opt, EPOCHS * STEPS, eta_min=0.00002
    )
    state = base.resume(folder, pin, ARM)
    history = []
    if state is not None:
        require(state["plan"] == plan_pin)
        history = state["history"]
        net.load_state_dict(state["model"])
        opt.load_state_dict(state["optimizer"])
        rate.load_state_dict(state["scheduler"])
    for epoch in range(len(history) + 1, EPOCHS + 1):
        net.train()
        rng = np.random.default_rng(previous.SEED + epoch)
        vals = []
        for ids, duos in zip(plan[epoch - 1], extra[epoch - 1], strict=True):
            opt.zero_grad(set_to_none=True)
            batch = base.batch(rows, *data, indices, ids, rng)
            loss = previous.update(net, batch, device, None)
            loss.backward()
            rank = full_view(net, rows, data[0], duos, device)
            (cfg["loss_weight"] * rank).backward()
            torch.nn.utils.clip_grad_norm_(
                net.parameters(), 8.0, error_if_nonfinite=True
            )
            opt.step()
            rate.step()
            vals.append(torch.stack([loss.detach(), rank.detach()]))
        mean = torch.stack(vals).mean(0).cpu().tolist()
        require(np.isfinite(mean).all())
        row = dict(epoch=epoch, loss=mean[0], competition=mean[1])
        if epoch % 3 == 0:
            f = folder / f"{epoch}.pt"
            base.save_state(f, {k: t.cpu() for k, t in net.state_dict().items()})
            row["model"] = checksum(f.read_bytes())
        if epoch == EPOCHS:
            row["validation"] = base.controls(net, valid, device)
        history.append(row)
        base.commit_epoch(
            folder,
            epoch,
            dict(
                protocol=pin,
                arm=ARM,
                plan=plan_pin,
                history=history,
                model=net.state_dict(),
                optimizer=opt.state_dict(),
                scheduler=rate.state_dict(),
            ),
        )
        print("epoch", epoch, *[round(x, 4) for x in mean], flush=True)
    return seal(
        folder / "selected.json",
        dict(arm=ARM, policy=pin, plan=plan_pin, history=history),
    )


def restore(output, pin):
    folder = output / ARM
    card = read(folder, "selected", pin)
    require(
        card["arm"] == ARM and read(output, "protocol", card["policy"]) == protocol()
    )
    require(read(output, "inputs", card["plan"])["protocol"] == card["policy"])
    require([s["epoch"] for s in card["history"]] == list(range(1, EPOCHS + 1)))
    step = card["history"][-1]
    net = networks.extend(networks.base.model("cpu"))
    raw = checked(folder / f"{EPOCHS}.pt", step["model"])
    net.load_state_dict(torch.load(BytesIO(raw), weights_only=True, map_location="cpu"))
    return net.eval(), step["validation"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    base.data.paths(parser)
    parser.add_argument("dest", type=Path)
    *inputs, out = vars(parser.parse_args()).values()
    torch.manual_seed(previous.SEED)
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    print("model", train(inputs, out))
