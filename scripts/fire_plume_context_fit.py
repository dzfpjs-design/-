"""Fit scene and single-frame alternatives before scoring any evaluation stream."""

from collections import defaultdict
from pathlib import Path
import argparse
import numpy as np

from scripts import fire_plume_context as rank
from scripts.fire_scene_candidates import PRIMARY, SELECTED, read, require, seal
from scripts.fire_site_data import batches
from scripts.fire_refine_data import code, proposals
from scripts.fire_refine_assess import report, validate
from scripts.fire_refine_crops import PREPARED
from scripts.fire_refine_metrics import _located

TRAIN = "cc385356ed70912d17fc06943f4663d8de9fedd2b7e01a24f943d40c141a30db"
ARMS = {"photo": rank.SPATIAL, "context": rank.SPATIAL + rank.HISTORY}


def training(folder, rows, archive):
    plan = read(folder, "index", TRAIN)
    require(plan["selection"] == SELECTED and plan["source"] == PREPARED)
    original = read(archive, "proposals", PREPARED)["rows"]
    scores = [None] * len(rows)
    for i, (part, positions) in enumerate(zip(plan["parts"], batches(rows), strict=True)):
        value = read(folder, str(i), part)
        require(
            value["positions"] == positions
            and value["selection"] == SELECTED
            and value["watches"] == [rows[k]["watch"] for k in positions]
        )
        for k, items in zip(positions, value["picks"], strict=True):
            require(scores[k] is None)
            validate(original[k], items)
            scores[k] = items
    require(all(x is not None for x in scores))
    return scores


def scores_for(name, rows, micro, archive, device="mps"):
    ref = read(archive, "results", PRIMARY)
    folder = archive / ("replay-" + device)
    idx = read(folder, "index", ref[device])
    proto = read(folder, "protocol", idx["protocol"])
    require(proto["selected"] == SELECTED and proto["device"] == device)
    parts = read(folder, name, idx["results"][name])
    require(
        parts["split"] == name
        and parts["protocol"] == idx["protocol"]
        and parts["watches"] == [x["watch"] for x in rows]
    )
    original = proposals(micro, device, name)
    for peaks, values in zip(original, parts["outputs"]["monitor"], strict=True):
        validate(peaks, values)
    return parts["outputs"]


def features(rows, values):
    require(len(rows) == len(values))
    result = [None] * len(rows)
    for positions in batches(rows):
        history = rank.SceneHistory()
        for i in positions:
            row = rows[i]
            result[i] = history.step(row["group"], row["stamp"], values[i])
    return result


def positions(options):
    return [option[key] for option in options for key in ("original", "box")]


def examples(rows, values, descriptors):
    """Balance events within early, later and pre-event cohorts. Unknown patches are not negatives."""
    zero = report.earliest(rows)
    pools = [defaultdict(list) for _ in range(3)]
    eligible = [0, 0, 0]
    for r, picks, x in zip(rows, values, descriptors, strict=True):
        require(r["split"] == "train" and len(x) == 2 * len(picks))
        if not picks:
            continue
        event = r["event"]
        lag = r["stamp"] - zero[event]
        if r["box"]:
            require(lag >= 0)
            k = int(lag >= 60)
            eligible[k] += 1
            positive = [i for i, box in enumerate(positions(picks)) if _located(box, [r["box"]])]
            if positive:
                pools[k][event].append((x[positive], np.full(len(positive), 1 / len(positive))))
        elif lag <= -300:
            eligible[2] += 1
            # Retain ordinary negatives as well as the two strongest competing regions.
            weights = np.full(len(x), 0.5 / len(x))
            for key in ("source", "score"):
                j = max(range(len(picks)), key=lambda i: picks[i][key])
                weights[j * 2 : j * 2 + 2] += 0.125
            pools[2][event].append((x, weights))
    xs = []
    ys = []
    ws = []
    for k, events in enumerate(pools):
        require(len(events) > 0)
        for group in events.values():
            for arr, weight in group:
                xs.append(arr)
                ys.extend([int(k != 2)] * len(weight))
                ws.extend(weight * (0.25 if k != 2 else 0.5) / (len(events) * len(group)))
    counts = [
        dict(eligible=count, used=sum(map(len, pool.values())), events=len(pool))
        for count, pool in zip(eligible, pools, strict=True)
    ]
    return (np.vstack(xs), ys, ws), counts


def calibration(rows, descriptors, model):
    require(all(row["split"] == "valid" for row in rows))
    zero = report.earliest(rows)
    negative = [
        float(rank.logits(model, x).max())
        for r, x in zip(rows, descriptors, strict=True)
        if len(x) and not r["box"] and r["stamp"] <= zero[r["event"]] - 300
    ]
    require(len(negative) == 151 and np.isfinite(negative).all())
    return dict(limit=max(negative), count=len(negative))


def aligned(rows, labels):
    require(
        all(
            r[k] == label[k]
            for r, label in zip(rows, labels, strict=True)
            for k in ("digest", "group", "stamp")
        )
    )


def train(root, encoded, micro, archive, output):
    groups = report.datasets(root, encoded)
    labels = report.source(root)
    train_rows = groups["train"][1]
    valid_rows = groups["valid"][1]
    aligned(train_rows, labels["train"])
    aligned(valid_rows, labels["valid"])
    frozen = training(output / "train", train_rows, archive)
    records, counts = examples(labels["train"], frozen, features(train_rows, frozen))
    valid = scores_for("valid", valid_rows, micro, archive)["monitor"]
    inputs = features(valid_rows, valid)
    models = {}
    for name, width in ARMS.items():
        model = rank.fit(*records, width)
        models[name] = dict(model=model, **calibration(labels["valid"], inputs, model))
    card = dict(
        train=TRAIN,
        selection=SELECTED,
        counts=counts,
        arms=models,
        code=code("fire_plume_context", "fire_plume_context_fit"),
    )
    print(counts, flush=True)
    print(seal(output / "rank.json", card))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "encoded", "micro", "archive", "output"):
        parser.add_argument(key, type=Path)
    train(**vars(parser.parse_args()))
