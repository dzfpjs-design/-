"""Paired ranking of smoke against the same fixed view before onset. Research only."""

import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from scripts.fire_codec_train import calibrate, decision, earliest, save_state
from scripts.fire_pair_model import PlumeNet, best, conv, loss
from scripts.fire_ridge_proposals import source, datasets
from scripts.fire_site_data import H, W, C, align_map, checked, checksum, load, require, seal, version

FITTING = "e256254feac7200fc5b730a7e49462635e875d624ee6697b148b4aa4da8b6fa8"
ARMS = ("single", "history", "rank")
SIDE, STEPS, EPOCHS, SEED = 224, 40, 24, 41831


def model(device):
    torch.manual_seed(SEED)
    net = PlumeNet()
    net.stem[0] = conv(C, 24, 2, 5)
    return net.to(device)


def background(rows, images):
    start = earliest(rows)
    return [
        i
        for i, row in enumerate(rows)
        if images[i] is not None and not row["box"] and row["stamp"] <= start[row["event"]] - 300
    ]


def pair_map(rows, images):
    before = background(rows, images)
    pools = [[], [], before]
    small = {}
    pairs = {}

    def view(k):
        if k not in small:
            small[k] = cv2.pyrDown(images[k][:, :, 0])
        return small[k]

    for i, row in enumerate(rows):
        if not row["box"] or images[i] is None:
            continue
        require(row["t"] >= 0)
        pools[int(row["t"] >= 60)].append(i)
        candidates = [
            j
            for j in before
            if rows[j]["group"] == row["group"]
            and rows[j]["size"] == row["size"]
            and rows[j]["event"] == row["event"]
        ]
        choices = []
        for j in sorted(candidates, key=lambda x: -rows[x]["stamp"]):
            require(rows[j]["stamp"] < row["stamp"] and rows[j]["digest"] != row["digest"])
            transform = align_map(view(i), view(j))
            if transform is not None:
                dx, dy = transform[:, 2]
                choices.append((j, int(round(dx)), int(round(dy))))
            if len(choices) == 6:
                break
        pairs[i] = choices
    require(all(pools))
    return pools, pairs


def crop(frame, x, y, side, mirror):
    tile = frame[y : y + side, x : x + side]
    require(tile.shape == (side, side, C))
    if mirror:
        tile = tile[:, ::-1]
    return cv2.resize(tile, (SIDE, SIDE), interpolation=cv2.INTER_LINEAR)


def batch(rows, images, pools, pairs, rng):
    ids = [int(i) for pool, n in zip(pools[:2], (4, 5), strict=True) for i in rng.choice(pool, n)]
    positive, comparison, labels, paired = [], [], [], []
    for i in ids:
        left, t, r, b = rows[i]["box"]
        cx, cy = (left + r) * W * 0.5, (t + b) * H * 0.5
        side = int(rng.choice([192, 224, 288, 384, 480, 608]))
        mirror = rng.random() < 0.5
        x = int(np.clip(cx - rng.uniform(0.12, 0.88) * side, 0, W - side))
        y = int(np.clip(cy - rng.uniform(0.12, 0.88) * side, 0, H - side))
        choices = [
            (j, x - dx, y - dy)
            for j, dx, dy in pairs[i]
            if 0 <= x - dx <= W - side and 0 <= y - dy <= H - side
        ]
        if choices:
            j, x2, y2 = choices[rng.integers(len(choices))]
        else:
            # No admissible same-camera comparison. Keep the positive and
            # an ordinary background crop, never use the latter for ranking.
            j = int(rng.choice(pools[2]))
            x2, y2 = rng.integers(W - side + 1), rng.integers(H - side + 1)
        positive.append(crop(images[i], x, y, side, mirror))
        comparison.append(crop(images[j], x2, y2, side, mirror))
        u = (cx - x) / side
        labels.append(
            [1.0, 1 - u if mirror else u, (cy - y) / side, (r - left) * W / side, (b - t) * H / side]
        )
        paired.append(bool(choices))
    a = torch.from_numpy(np.stack(positive + comparison))
    truth = torch.tensor(labels, dtype=torch.float32)
    return a, torch.cat([truth, torch.zeros_like(truth)]), torch.tensor(paired)


def normalize(x, arm):
    z = x.to(torch.float32).permute(0, 3, 1, 2)
    first = [
        (z[:, 0:1] - 120.0) / 60.0,
        (z[:, 1:2] - 128.0) / 32.0,
        (z[:, 2:3] - 128.0) / 36.0,
        (z[:, 3:4] - 5.0) / 8.0,
    ]
    rest = (z[:, 4:] - 128.0) / 35.0 if arm != "single" else torch.zeros_like(z[:, 4:])
    return torch.cat([*first, rest], dim=1).clamp(-4.0, 4.0).contiguous()


def preference(y, truth, paired):
    # Compare the labelled centre to the strongest nearby logit in the
    # registered older patch. Ignore unmatched crops, including all fallback negatives.
    n = paired.numel()
    require(len(y) == 2 * n)
    h, w = y.shape[-2:]
    xy = truth[:n, 1:3]
    ids = ((xy[:, 1] * h).long().clamp(0, h - 1) * w + (xy[:, 0] * w).long().clamp(0, w - 1)).unsqueeze(-1)
    target = y[:n, 0].flatten(1).gather(1, ids).squeeze(1)
    negatives = F.max_pool2d(y[n:, :1], 5, stride=1, padding=2).flatten(1).gather(1, ids).squeeze(1)
    gap = F.softplus(1.0 + negatives - target)
    return (paired.float() * gap).sum() / paired.float().sum().clamp(min=1.0)


@torch.inference_mode()
def predict(net, images, arm, device):
    net.eval()
    output = [dict(state="unavailable") for _ in images]
    valid = [i for i, frame in enumerate(images) if frame is not None]
    for start in range(0, len(valid), 8):
        ids = valid[start : start + 8]
        x = torch.from_numpy(np.stack([images[i] for i in ids])).to(device)
        scores = net(normalize(x, arm))
        require(torch.isfinite(scores).all().item())
        for i, guess in zip(ids, best(scores), strict=True):
            output[i] = dict(state="ok", **guess)
    return output


def policy(device):
    files = [
        "fire_site_fit",
        "fire_pair_model",
        "fire_pair_train",
        "fire_codec_train",
        "fire_ridge_proposals",
        "fire_codec_pairs",
    ]
    return dict(
        source={
            **version(),
            **{k: checksum(Path(__file__).with_name(k + ".py").read_bytes()) for k in files},
        },
        device=device,
        torch=str(torch.__version__),
        cv=cv2.__version__,
        numpy=np.__version__,
        arms=list(ARMS),
        manifest=FITTING,
        epochs=EPOCHS,
        steps=STEPS,
        seed=SEED,
        patch=SIDE,
    )


def validate_resume(state, pin, arm, epoch, folder):
    require(state["protocol"] == pin and state["arm"] == arm and 1 <= epoch <= EPOCHS)
    history = state["history"]
    require([r["epoch"] for r in history] == list(range(1, epoch + 1)))
    require(state["scheduler"]["last_epoch"] == epoch * STEPS)
    for row in history:
        if row["epoch"] % 3 == 0:
            checked(folder / (str(row["epoch"]) + ".pt"), row["model"])


def resume(folder, pin, arm):
    previous = sorted(folder.glob("done-*.json"))
    if not previous:
        return None
    epoch = len(previous)
    require([p.name for p in previous] == [f"done-{k:03d}.json" for k in range(1, epoch + 1)])
    marker = json.loads(previous[-1].read_bytes())
    file = folder / f"resume-{epoch % 2}.pt"
    state = torch.load(BytesIO(checked(file, marker["weight"])), weights_only=True, map_location="cpu")
    validate_resume(state, pin, arm, epoch, folder)
    return state


def commit_epoch(folder, epoch, state):
    # A failure during a write leaves the previous, verified slot intact.
    file = folder / f"resume-{epoch % 2}.pt"
    save_state(file, state)
    seal(folder / f"done-{epoch:03d}.json", dict(weight=checksum(file.read_bytes())))


def fit(folder, pin, arm, rows, arrays, pools, pairs, validation, valid_frames, device):
    net = model(device)
    opt = torch.optim.AdamW(net.parameters(), lr=0.0018, weight_decay=0.003)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(opt, EPOCHS * STEPS, eta_min=0.00012)
    record = []
    checkpoints = folder / arm
    checkpoints.mkdir(exist_ok=True)
    state = resume(checkpoints, pin, arm)
    if state is not None:
        record = state["history"]
        net.load_state_dict(state["model"])
        opt.load_state_dict(state["optimizer"])
        schedule.load_state_dict(state["scheduler"])
    for epoch in range(len(record) + 1, EPOCHS + 1):
        start = monotonic()
        rng = np.random.default_rng(SEED + epoch)
        net.train()
        losses = []
        for _ in range(STEPS):
            x, truth, paired = [v.to(device) for v in batch(rows, arrays, pools, pairs, rng)]
            opt.zero_grad(set_to_none=True)
            pred = net(normalize(x, arm))
            score = loss(pred, truth)
            if arm == "rank":
                score = score + 0.8 * preference(pred, truth, paired)
            score.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 8.0)
            opt.step()
            schedule.step()
            losses.append(score.detach())
        avg = torch.stack(losses).mean().item()
        require(np.isfinite(avg))
        row = dict(epoch=epoch, objective=avg)
        if epoch % 3 == 0:
            guesses = predict(net, valid_frames, arm, device)
            row.update(calibrate(validation, guesses))
            choice = checkpoints / f"{epoch}.pt"
            save_state(choice, {key: t.cpu() for key, t in net.state_dict().items()})
            row["model"] = checksum(choice.read_bytes())
        record.append(row)
        commit_epoch(
            checkpoints,
            epoch,
            dict(
                protocol=pin,
                arm=arm,
                history=record,
                model=net.state_dict(),
                scheduler=schedule.state_dict(),
                optimizer=opt.state_dict(),
            ),
        )
        print(arm, epoch, round(avg, 4), row.get("hits"), round(monotonic() - start, 2), flush=True)
    require(len(record) == EPOCHS)
    return dict(history=record, choice=decision(record))


def train(root, encoded, dest, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    cache = dest / "cache"
    items = json.loads(checked(cache / "fitting.json", FITTING))
    where = dest / "training"
    pin = seal(where / "protocol.json", policy(device))
    sets, parts = datasets(root, encoded), source(root)
    arrays = load(cache / "train", sets["train"][1], items["train"])
    validation = load(cache / "valid", sets["valid"][1], items["valid"])
    pools, pairs = pair_map(parts["train"], arrays)
    pair_pin = seal(where / "pairs.json", pairs)
    print(
        "crops",
        list(map(len, pools)),
        "paired",
        [sum(bool(pairs[i]) for i in s) for s in pools[:2]],
        "protocol",
        pin,
        flush=True,
    )
    results = {}
    for arm in ARMS:
        results[arm] = fit(
            where, pin, arm, parts["train"], arrays, pools, pairs, parts["valid"], validation, device
        )
    print(seal(where / "selected.json", dict(protocol=pin, pairs=pair_pin, results=results)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "encoded", "dest"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--device", choices=("mps", "cpu"), default="mps")
    args = parser.parse_args()
    train(args.root.resolve(), args.encoded, args.dest, args.device)
