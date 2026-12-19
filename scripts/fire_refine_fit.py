"""Fit two matching local camera heads on non-holdout history and fix validation cutoffs."""

from pathlib import Path
from time import monotonic
import argparse
import cv2
import numpy as np
import torch

from scripts import fire_site_fit as site
from scripts.fire_camera_interval import overlap
from scripts.fire_refine_data import code, references, RUNS
from scripts.fire_refine_crops import (
    NATIVE,
    PREPARED,
    dataset,
    gray,
    pixels,
    pools,
    batch,
)
from scripts.fire_refine_model import LocalPlume, choices, predict, windows
from scripts.fire_site_data import checksum, require, seal

MODES = ("monitor", "native")
SEED = 74603


def policy():
    return dict(
        code=code(
            "fire_refine_data",
            "fire_refine_crops",
            "fire_refine_fit",
            "fire_refine_model",
        ),
        environment=site.policy("mps"),
        original=RUNS,
        raw=NATIVE,
        proposals=PREPARED,
        modes=list(MODES),
        seed=SEED,
    )


def calibrate(rows, guesses, threshold):
    require(all(row["split"] == "valid" for row in rows))
    zero = site.earliest(rows)
    negative = [
        max(p["score"] for p in preds)
        for row, preds in zip(rows, guesses, strict=True)
        if preds and not row["box"] and row["stamp"] <= zero[row["event"]] - 300
    ]
    require(len(negative) >= 50)
    limit = max(negative)
    early = set()
    hits = 0
    support = 0.0
    for row, preds in zip(rows, guesses, strict=True):
        if not row["box"]:
            continue
        best = choices(preds, threshold, limit)["joint"]
        hit = overlap(best, row["box"])
        support += hit
        if hit >= 0.5:
            hits += 1
            if 0 <= row["stamp"] - zero[row["event"]] < 60:
                early.add(row["event"])
    return dict(
        limit=limit,
        negative=len(negative),
        early=len(early),
        hits=hits,
        overlap=support,
    )


def train(folder, pin, mode, rows, images, raw, bags, valid, cache, threshold):
    folder.mkdir(exist_ok=True)
    torch.manual_seed(SEED)
    net = LocalPlume().to("mps")
    opt = torch.optim.AdamW(net.parameters(), lr=0.0018, weight_decay=0.003)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
        opt, site.EPOCHS * site.STEPS, eta_min=0.00010
    )
    saved = site.resume(folder, pin, mode)
    history = []
    if saved is not None:
        history = saved["history"]
        net.load_state_dict(saved["model"])
        opt.load_state_dict(saved["optimizer"])
        scheduler.load_state_dict(saved["scheduler"])
    from scripts.fire_refine_model import objective

    for epoch in range(len(history) + 1, site.EPOCHS + 1):
        start = monotonic()
        net.train()
        rng = np.random.default_rng(SEED + epoch)
        losses = []
        for _ in range(site.STEPS):
            x, y = batch(rows, images, raw, bags, rng)
            opt.zero_grad(set_to_none=True)
            loss = objective(net(x.to("mps")), y.to("mps"))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 6.0)
            opt.step()
            scheduler.step()
            losses.append(loss.detach())
        mean = torch.stack(losses).mean().item()
        require(np.isfinite(mean))
        row = dict(epoch=epoch, objective=mean)
        if epoch % 3 == 0:
            predictions = predict(net, cache, len(valid), "mps")
            row.update(calibrate(valid, predictions, threshold))
            path = folder / (str(epoch) + ".pt")
            site.save_state(path, {k: v.cpu() for k, v in net.state_dict().items()})
            row["model"] = checksum(path.read_bytes())
        history.append(row)
        site.commit_epoch(
            folder,
            epoch,
            dict(
                protocol=pin,
                arm=mode,
                history=history,
                model=net.state_dict(),
                optimizer=opt.state_dict(),
                scheduler=scheduler.state_dict(),
            ),
        )
        print(
            mode,
            epoch,
            round(mean, 4),
            row.get("hits"),
            round(monotonic() - start, 2),
            flush=True,
        )
    return dict(history=history, choice=site.decision(history))


def views(images, pair, mode):
    require(mode in MODES)
    return [
        None
        if frame is None
        else (gray(pair, i) if mode == "native" else frame[:, :, 0])
        for i, frame in enumerate(images)
    ]


def fit(root, encoded, archive, out):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    labels = site.source(root)
    groups = site.datasets(root, encoded)
    inputs = {}
    for key in ("train", "valid"):
        rows = groups[key][1]
        require(
            all(
                a["digest"] == b["digest"]
                for a, b in zip(rows, labels[key], strict=True)
            )
        )
        imgs, guesses = dataset(key, rows, archive, out, "mps")
        inputs[key] = (imgs, guesses, pixels(out, key, rows))
    imgs, guesses, raw = inputs["train"]
    valid, preds, vraw = inputs["valid"]
    bags = pools(labels["train"], guesses)
    print("event/frame pools", [(len(b), sum(map(len, b))) for b in bags], flush=True)
    folder = out / "fit"
    pin = seal(folder / "protocol.json", policy())
    _, index, _ = references(archive, "mps")
    threshold = index["limits"]["history"]
    results = {}
    for mode in MODES:
        validation = windows(valid, views(valid, vraw, mode), preds)
        results[mode] = train(
            folder / mode,
            pin,
            mode,
            labels["train"],
            imgs,
            views(imgs, raw, mode),
            bags,
            labels["valid"],
            validation,
            threshold,
        )
    print(
        seal(
            folder / "selection.json",
            dict(policy=pin, results=results, threshold=threshold),
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for k in ("root", "encoded", "archive", "out"):
        parser.add_argument(k, type=Path)
    fit(**vars(parser.parse_args()))
