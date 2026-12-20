"""Learn directly from marked plumes, including unavailable temporal inputs and old misses."""

import argparse
from collections import defaultdict
from time import monotonic
from io import BytesIO

import numpy as np
import cv2
import torch

from scripts import fire_veil_data as data
from scripts import fire_plume_quality as detector
from scripts.fire_refine_data import (
    BASE,
    candidates,
    code,
    read,
    require,
    checked,
    seal,
    checksum,
)
from scripts.fire_site_fit import (
    EPOCHS,
    STEPS,
    earliest,
    decision,
    calibrate,
    save_state,
    commit_epoch,
    resume,
)
from scripts.fire_site_data import W, H


SIDE = 256
SEED = 63147
COUNTS = (2, 2, 4)
ARM = "overlap"


def protocol():
    return dict(
        initial=BASE,
        data=data.signature(),
        fit=detector.base.FITTING,
        training_only=True,
        code=code(
            "fire_plume_quality",
            "fire_plume_quality_fit",
            "fire_site_fit",
            "fire_codec_train",
            "fire_micro_peaks",
            "fire_site_data",
            "fire_pair_model",
            "fire_veil_data",
            "fire_ridge_proposals",
        ),
        seed=SEED,
        epochs=EPOCHS,
        steps=STEPS,
        side=SIDE,
        device="mps",
        torch=str(torch.__version__),
        numpy=np.__version__,
        cv=cv2.__version__,
    )


def pools(rows):
    zero = earliest(rows)
    ids = [[], [], [], []]
    same = defaultdict(list)
    for i, row in enumerate(rows):
        require(row["split"] == "train")
        lag = row["stamp"] - zero[row["event"]]
        if row["box"]:
            require(lag >= 0)
            ids[0 if lag < 60 else 1 if lag == 60 else 2].append(i)
        elif lag <= -300:
            ids[3].append(i)
            same[(row["event"], row["group"], tuple(row["size"]))].append(i)
    require(all(ids))
    return ids, same


def schedule(ids):
    rng = np.random.default_rng(SEED)
    batches = []
    for pool, count in zip(ids[:3], COUNTS, strict=True):
        n = EPOCHS * STEPS * count
        order = np.concatenate(
            [rng.permutation(pool) for _ in range((n + len(pool) - 1) // len(pool))]
        )[:n]
        require(set(order) == set(pool))
        batches.append(order.reshape(EPOCHS, STEPS, count))
    return np.concatenate(batches, axis=-1)


def load(args, name, labels):
    root, encoded, site, micro, archive, previous, out = args
    require(name in ("train", "valid"))
    folder, suffix, rows, meta, scores = data.split(*args[:-1], name)
    data.fit.aligned(rows, labels)
    data.sources(rows, meta, scores)
    inputs = read(out / "cache", "fitting", detector.base.FITTING)
    require(inputs[name] == data.references(micro, "mps")[2][name])
    images = data.site.load(out / "cache" / name, rows, inputs[name])
    available = []
    for i, (r, img) in enumerate(zip(rows, images, strict=True)):
        registered = img is not None
        require(registered == meta[i][2])
        available.append(registered)
        if not registered:
            raw = checked(folder / (r["digest"] + suffix), r["watch"])
            images[i] = detector.current(raw, r["size"])
    return images, available, scores


def origin(box, rng):
    left, t, right, b = np.array(box) * [W, H, W, H]
    require(0 <= left < right <= W and 0 <= t < b <= H)
    side = int(rng.choice([128, 160, 224, 256, 320, 416, 576]))
    # Never silently truncate a label, including at a picture boundary.
    side = min(H, max(side, int(np.ceil(max(right - left, b - t))) + 2))

    def axis(lo, hi, edge):
        a = max(0, int(np.ceil(hi - side)))
        z = min(int(np.floor(lo)), edge - side)
        require(a <= z)
        return int(rng.integers(a, z + 1))

    return axis(left, right, W), axis(t, b, H), side


def crop(image, x, y, side, flip):
    window = image[y : y + side, x : x + side]
    require(window.shape == (side, side, 8))
    if flip:
        window = window[:, ::-1]
    if side > SIDE:
        # General-area resampling only supports up to four channels per call.
        return np.concatenate(
            [
                cv2.resize(
                    window[:, :, k : k + 4], (SIDE, SIDE), interpolation=cv2.INTER_AREA
                )
                for k in (0, 4)
            ],
            axis=2,
        )
    return cv2.resize(window, (SIDE, SIDE), interpolation=cv2.INTER_LINEAR)


def label(box, x, y, side, flip):
    left, t, right, b = np.array(box) * [W, H, W, H]
    a, bx = (left - x) / side, (right - x) / side
    c, d = (t - y) / side, (b - y) / side
    require(0 <= a < bx <= 1 and 0 <= c < d <= 1)
    cx = (a + bx) * 0.5
    return [1.0, 1 - cx if flip else cx, (c + d) * 0.5, bx - a, d - c]


def batch(rows, images, registered, scores, index, positives, rng):
    ids, same = index
    samples, truth, available = [], [], []
    for i in positives:
        row = rows[i]
        mirrored = bool(rng.integers(2))
        x, y, side = origin(row["box"], rng)
        samples.append(crop(images[i], x, y, side, mirrored))
        truth.append(label(row["box"], x, y, side, mirrored))
        choices = same.get((row["event"], row["group"], tuple(row["size"])))
        if choices and rng.random() < 0.5:
            j = int(rng.choice(choices))
        else:
            j = int(rng.choice(ids[3]))
            if scores[j] and rng.random() < 0.75:
                xb, yt, xr, yb = scores[j][0]["original"]
                x = int(
                    np.clip(
                        (xb + xr) * W * 0.5 - side * rng.uniform(0.15, 0.85),
                        0,
                        W - side,
                    )
                )
                y = int(
                    np.clip(
                        (yt + yb) * H * 0.5 - side * rng.uniform(0.15, 0.85),
                        0,
                        H - side,
                    )
                )
            else:
                x, y = int(rng.integers(W - side + 1)), int(rng.integers(H - side + 1))
        samples.append(crop(images[j], x, y, side, mirrored))
        truth.append([0.0] * 5)
        for k in (i, j):
            available.append(registered[k] and rng.random() >= 0.15)
    return (
        torch.from_numpy(np.stack(samples)),
        torch.tensor(available),
        torch.tensor(truth, dtype=torch.float32),
    )


def controls(net, valid, device):
    rows, images, registered = valid
    default = list(detector.forecast(net, images, registered, device))
    solo = list(detector.forecast(net, images, [False] * len(rows), device))
    both = {}
    for head in detector.HEADS:
        standard = [
            dict(state="ok", **r[head][0]) if known else dict(state="unavailable")
            for r, known in zip(default, registered, strict=True)
        ]
        single = [dict(state="ok", **r[head][0]) for r in solo]
        temporal = calibrate(rows, standard)
        independent = calibrate(rows, single)
        require(temporal["negative"] == 151 and independent["negative"] >= 151)
        both[head] = dict(temporal=temporal, single=independent)
    return both


def choose(record):
    # One checkpoint for both scorers. The current-image comparison has no say in selection.
    table = [
        dict(**r["validation"]["quality"]["temporal"], epoch=r["epoch"])
        for r in record
        if "validation" in r
    ]
    chosen = decision(table)
    return record[chosen["epoch"] - 1]


def train(args):
    device = "mps"
    out = args[-1]
    folder = out / ARM
    folder.mkdir(exist_ok=True)
    pin = seal(out / "protocol.json", protocol())
    labels = data.fit.report.source(args[0])
    rows = labels["train"]
    inputs = load(args, "train", rows)
    validation = load(args, "valid", labels["valid"])
    index = pools(rows)
    plan = schedule(index[0])
    coverage = dict(
        positive=[len(bucket) for bucket in index[0][:3]],
        registered=[sum(inputs[1][i] for i in bucket) for bucket in index[0][:3]],
        sampled=len(set(plan.flatten())),
        negative=len(index[0][-1]),
    )
    require(
        coverage["positive"] == [28, 30, 361]
        and coverage["registered"] == [26, 28, 270]
    )
    plan_pin = seal(
        out / "schedule.json",
        dict(policy=pin, coverage=coverage, samples=plan.tolist()),
    )
    print("coverage", coverage, flush=True)
    pretrained = candidates(args[2] / "training", BASE, device)["history"][0].cpu()
    torch.manual_seed(SEED)
    net = detector.extend(pretrained).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=0.00065, weight_decay=0.003)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        opt, EPOCHS * STEPS, eta_min=0.00004
    )
    state = resume(folder, pin, ARM)
    history = []
    if state is not None:
        require(state["plan"] == plan_pin)
        history = state["history"]
        net.load_state_dict(state["model"])
        opt.load_state_dict(state["optimizer"])
        scheduler.load_state_dict(state["scheduler"])
    for epoch in range(len(history) + 1, EPOCHS + 1):
        start = monotonic()
        net.train()
        rng = np.random.default_rng(SEED + epoch)
        vals = []
        for ids in plan[epoch - 1]:
            x, usable, truth = [
                v.to(device) for v in batch(rows, *inputs, index, ids, rng)
            ]
            opt.zero_grad(set_to_none=True)
            loss = detector.loss(net(detector.encode(x, usable)), truth)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 8.0)
            opt.step()
            scheduler.step()
            vals.append(loss.detach())
        value = torch.stack(vals).mean().item()
        require(np.isfinite(value))
        entry = dict(epoch=epoch, loss=value)
        if epoch % 3 == 0:
            entry["validation"] = controls(
                net, (labels["valid"], *validation[:2]), device
            )
            path = folder / f"{epoch}.pt"
            save_state(path, {k: t.cpu() for k, t in net.state_dict().items()})
            entry["model"] = checksum(path.read_bytes())
        history.append(entry)
        commit_epoch(
            folder,
            epoch,
            dict(
                protocol=pin,
                arm=ARM,
                plan=plan_pin,
                history=history,
                model=net.state_dict(),
                scheduler=scheduler.state_dict(),
                optimizer=opt.state_dict(),
            ),
        )
        print(epoch, round(value, 4), round(monotonic() - start, 2), flush=True)
    result = dict(
        history=history,
        choice=choose(history),
        policy=pin,
        schedule=plan_pin,
        development_only=True,
    )
    print("model", seal(out / "selected.json", result), flush=True)


def restore(out, pin):
    trial = read(out, "selected", pin)
    require(read(out, "protocol", trial["policy"]) == protocol())
    plan = read(out, "schedule", trial["schedule"])
    require(plan["policy"] == trial["policy"] and trial["development_only"] is True)
    require([r["epoch"] for r in trial["history"]] == list(range(1, EPOCHS + 1)))
    step = trial["choice"]
    require(choose(trial["history"]) == step)
    net = detector.extend(detector.base.model("cpu"))
    raw = checked(out / ARM / f"{step['epoch']}.pt", step["model"])
    net.load_state_dict(torch.load(BytesIO(raw), weights_only=True, map_location="cpu"))
    return net.eval(), step["validation"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    data.paths(parser)
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    train(tuple(vars(parser.parse_args()).values()))
