"""Causal replay of seven additional historical streams with a frozen monitor model."""

from collections import Counter
import argparse
from pathlib import Path

import cv2
import torch

from scripts.fire_refine_control import source, COUNTS, sequence, notify
from scripts.fire_refine_data import BASE, candidates, code, extra, infer, read, site
from scripts.fire_refine_replay import selection, local_model, predict, windows
from scripts.fire_site_data import checked, require, seal, stream, checksum

SELECTED = "32ffa601d512322a1218c7480c4faec73c0813e4dd32b87cec2b1335be601a0f"


def check_rows(rows, plan, seen, watches):
    previous = None
    for row, item in zip(rows, plan, strict=True):
        require(
            row["digest"] == item["key"]
            and row["stamp"] == item["stamp"]
            and row["group"] == item["group"]
        )
        require(previous is None or previous < row["stamp"])
        previous = row["stamp"]
        require(row["digest"] not in seen and row["watch"] not in watches)
        seen.add(row["digest"])
        watches.add(row["watch"])


def spans(rows):
    return dict(
        frames=len(rows),
        first=rows[0]["stamp"],
        last=rows[-1]["stamp"],
        gaps=[
            i
            for i in range(1, len(rows))
            if rows[i]["stamp"] - rows[i - 1]["stamp"] > 150
        ],
    )


def features(folder, rows):
    def image(row):
        return checked(folder / (row["digest"] + ".jpg"), row["watch"])

    # Preserve temporal state across output batches. The source stream alone
    # governs camera changes, missing history and post-outage warm-up.
    for row, (clocks, array, methods) in zip(rows, stream(rows, image), strict=True):
        require(all(t < row["stamp"] for t in clocks))
        yield (
            array,
            dict(
                stamp=row["stamp"],
                watch=row["watch"],
                prior=clocks,
                state="ok"
                if array is not None
                else ("alignment" if clocks else "history"),
                modes=methods,
            ),
        )


def observe(frames, net, model, device):
    images = [frame for frame, row in frames]
    peaks = infer(net, images, device)
    cache = windows(
        images, [img[:, :, 0] if img is not None else None for img in images], peaks
    )
    preds = predict(model, cache, len(images), device)
    for (_, row), picks in zip(frames, preds, strict=True):
        require(bool(picks) == (row["state"] == "ok"))
        # Only the first and joint-best candidate affect any screen decision.
        yield dict(
            row,
            scores=[]
            if not picks
            else [picks[0], max(picks, key=lambda p: p["score"])],
        )


def run(root, encoded, prior, out, device, wait):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    path = out / "controls"
    archive = source(root)
    groups = site.datasets(root, encoded)
    extension = extra(prior, groups)
    exposed = [r for folder, rows in groups.values() for r in rows] + extension
    seen = {r["digest"] for r in exposed}
    watches = {r["watch"] for r in exposed}
    require(len(seen) == len(watches) == len(exposed) == 7142)
    lock = selection(out, SELECTED)
    net, choice = candidates(prior / "training", BASE, "mps")["history"]
    require(choice["limit"] == lock["threshold"])
    local = local_model(out, "monitor", lock["results"]["monitor"]["choice"], device)
    directory = path / device
    policy = seal(
        directory / "policy.json",
        dict(
            device=device,
            base=BASE,
            selection=SELECTED,
            code=code("fire_refine_control", "fire_refine_stream"),
        ),
    )
    parts = {}
    for key, n in COUNTS.items():
        folder = path / key
        rows, pin = sequence(folder, wait)
        check_rows(rows, archive[key], seen, watches)
        require(len(rows) == n)
        marker = directory / (key + ".done")
        if marker.exists():
            digest = marker.read_text()
            card = read(directory, key, digest)
            require(
                card["input"] == pin and card["policy"] == policy and card["key"] == key
            )
        else:
            buffer = []
            predictions = []
            for pair in features(folder, rows):
                buffer.append(pair)
                if len(buffer) == 96:
                    predictions.extend(observe(buffer, net, local, device))
                    buffer.clear()
            if buffer:
                predictions.extend(observe(buffer, net, local, device))
            require(len(predictions) == n)
            card = dict(
                input=pin, policy=policy, key=key, rows=predictions, control=spans(rows)
            )
            digest = seal(directory / (key + ".json"), card)
            require(checksum((directory / (key + ".json")).read_bytes()) == digest)
            notify(marker, digest)
        print(key, Counter(v["state"] for v in card["rows"]), flush=True)
        parts[key] = digest
    print(
        seal(directory / "predictions.json", dict(policy=policy, parts=parts)),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("root", "encoded", "prior", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--device", required=True, choices=("mps", "cpu"))
    parser.add_argument("--wait", type=int, default=0)
    run(**vars(parser.parse_args()))
