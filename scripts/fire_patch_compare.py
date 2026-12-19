"""Verify frozen predictions and measure how much extra work each candidate would cause."""

import argparse
from collections import Counter
from io import BytesIO
from pathlib import Path

import numpy as np

from scripts import fire_patch_archive as archive
from scripts import fire_patch_filters as filters
from scripts import fire_patch_fit as fit
from scripts import fire_ring_replay as replay
from scripts.fire_feature_maps import checked, seal
from scripts.fire_prior_cues import require
from scripts.fire_ring_compare import (
    extra,
    first_alarm,
    hit,
    measurements,
    pressure,
    read,
)


def tree_mean(weights, stage, data):
    """Reproduce the frozen models without importing executable model objects."""
    require(data.ndim == 2 and np.isfinite(data).all())
    cols = 2 if stage == "rank" else 4
    total = np.zeros((len(data), cols))
    for n in range(128):
        tree = weights[f"{stage}_{n}"]
        require(tree.shape[1] == 4 + cols and np.isfinite(tree).all())
        here = np.zeros(len(data), np.int32)
        for _ in range(18):
            (active,) = np.where(tree[here, 0] >= 0)
            if len(active) == 0:
                break
            node = here[active]
            field = tree[node, 2].astype(np.int32)
            go_right = data[active, field] > tree[node, 3]
            here[active] = tree[node, go_right.astype(np.int32)]
        require(np.all(tree[here, 0] == -1))
        total += tree[here, 4:]
    return total / 128


def reproduce(model, samples):
    """Reconstruct the final proposal from the verified candidate tensors."""
    nonempty = [s for s in samples if s is not None]
    require(nonempty)
    joined = np.vstack(nonempty)
    with np.load(BytesIO(model), allow_pickle=False) as weights:
        score = tree_mean(weights, "rank", joined[:, 2:])[:, 1]
        bounds = np.r_[0, np.cumsum([len(x) for x in nonempty])]
        winners = [
            lo + score[lo:hi].argmax()
            for lo, hi in zip(bounds[:-1], bounds[1:], strict=True)
        ]
        anchors = joined[winners]
        steps = tree_mean(weights, "regress", anchors[:, 2:])
    centers = anchors[:, :2] + steps[:, :2] * anchors[:, 2:4]
    radius = np.exp(steps[:, 2:]) * anchors[:, 2:4] / 2
    boxes = np.clip(np.c_[centers - radius, centers + radius], 0, 1)
    predictions = iter(
        dict(
            score=round(float(score[p]), 7),
            box=box.tolist(),
            raw_center=joined[p, :2].tolist(),
            scale=int(joined[p, 6]),
        )
        for p, box in zip(winners, boxes, strict=True)
    )
    return [None if s is None else next(predictions) for s in samples]


def identical(outputs, frozen):
    # sklearn accumulates 128 trees in worker completion order. Allow only rounding
    # noise in the four double-precision corner values, never in the winner or score.
    if len(outputs) != len(frozen):
        return False
    for a, b in zip(outputs, frozen, strict=True):
        if a is None or b is None:
            if a is not b:
                return False
            continue
        if a.keys() != b.keys() or any(a[k] != b[k] for k in a if k != "box"):
            return False
        if len(b["box"]) != 4 or not np.allclose(a["box"], b["box"], rtol=0, atol=1e-12):
            return False
    return True


def shards(folder, name, pin, records):
    source = folder / "features" / name
    indexes = read(source / "index.json", pin)
    result = {k: [] for k in filters.ARMS}
    timings = []
    for start, checksum in zip(range(0, len(records), fit.BATCH), indexes, strict=True):
        items = records[start : start + fit.BATCH]
        part = read(source / f"{start}.json", checksum)
        require(
            part["ids"] == [r["watch"] for r in items]
            and len(part["costs"]) == len(items)
        )
        timings.extend(part["costs"])
        packed = checked(source / f"{start}.npz", part["sha"])
        with np.load(BytesIO(packed), allow_pickle=False) as files:
            for j, record in enumerate(items):
                for arm in filters.ARMS:
                    key = f"{arm}_{j}"
                    points = files[key] if key in files else None
                    if points is not None:
                        require(
                            record["state"] == "ready"
                            and np.isfinite(points).all()
                            and 0
                            < len(points)
                            <= 2 * len(filters.SCALES) * filters.LIMIT
                        )
                    result[arm].append(points)
    return result, timings


def inside(center, truth):
    return truth[0] <= center[0] <= truth[2] and truth[1] <= center[1] <= truth[3]


def measure(records, scores, predictions, candidates, cutoff, labels=None):
    before = replay.background(labels) if labels is not None else set()
    data = []
    for i, (rec, base, pred, pool) in enumerate(
        zip(records, scores, predictions, candidates, strict=True)
    ):
        require(
            rec["watch"] == base["watch"]
            and rec["i"] == i
            and (pred is None) == (pool is None)
        )
        proposal = extra(base, pred, cutoff)
        entry = dict(
            i=i,
            new=bool(proposal),
            weak=base["weak"],
            alarm=base["alarm"],
            state=rec["state"],
            candidates=0 if pool is None else len(pool),
        )
        if labels is not None:
            r = labels[i]
            require(r["digest"] == base["digest"] and r["stamp"] == rec["stamp"])
            truth = r["box"]
            entry.update(
                group=r["group"],
                stamp=r["stamp"],
                t=r["t"],
                labeled=bool(truth),
                before=i in before,
            )
            if truth:
                proposed = [] if pool is None else pool[:, :2]
                entry.update(
                    candidate=any(inside(pt, truth) for pt in proposed),
                    centered=bool(pred and inside(pred["raw_center"], truth)),
                    peak=hit(pred and pred["box"], truth),
                    existing=hit(base["cue"], truth),
                    added=hit(proposal, truth),
                    combined=hit(base["cue"] or proposal, truth),
                )
        data.append(entry)
    return data


def slice_counts(rows):
    counts = measurements(rows)
    counts["centered"] = [
        sum(bool(r["centered"]) for r in rows),
        len({r["group"] for r in rows if r["centered"]}),
    ]
    counts["ready"] = [
        sum(r["state"] == "ready" for r in rows),
        len({r["group"] for r in rows if r["state"] == "ready"}),
    ]
    return counts


def results(series, days):
    marked = [r for r in series if r["labeled"]]
    clocks = first_alarm(marked)
    return dict(
        cameras=clocks,
        early=slice_counts([r for r in marked if 0 <= r["t"] < 60]),
        inclusive=slice_counts([r for r in marked if 0 <= r["t"] <= 60]),
        from_mark=slice_counts(
            [r for r in marked if r["stamp"] - clocks[r["group"]]["first"] <= 60]
        ),
        whole=slice_counts(marked),
        before=pressure([r for r in series if r["before"]]),
        states=Counter(r["state"] for r in series),
        day_states=Counter(r["state"] for r in days),
        days=[pressure(days[:1440]), pressure(days[1440:])],
        mean_candidates=round(float(np.mean([r["candidates"] for r in series])), 2),
    )


def compare(root, folder, pins):
    prior = root / "远景烟羽解码训练-1218"
    opened, parts = replay.setup(root, prior)
    records = fit.open_records(folder / "data", opened)
    frozen = read(folder / "frozen.json", pins["frozen"])
    policy = read(folder / "method.json", frozen["method"])
    require(policy["pins"] == fit.PINS and policy["history"] == archive.protocol())
    for path in (filters.__file__, fit.__file__):
        checked(Path(path), policy["scripts"][Path(path).name])
    checked(folder / "kernels.npz", frozen["kernels"])
    baseline = read(prior / "baseline.json", replay.BASE)
    require((baseline["index"], baseline["days"]) == (replay.INDEX, replay.DAYS))
    valid, _ = shards(folder, "valid", frozen["validation"], records["valid"])
    models, limits, observed = {}, {}, {}
    for arm in filters.ARMS:
        fixed = frozen["policy"][arm]
        models[arm] = checked(folder / (arm + ".npz"), fixed["weights"])
        require(identical(reproduce(models[arm], valid[arm]), fixed["validation"]))
        limit, n = replay.threshold(fixed["validation"], parts["valid"])
        require((limit, n) == (fixed["limit"], fixed["controls"]))
        limits[arm] = limit
    for name in ("timeline", "days"):
        output = read(folder / (name + ".json"), pins[name])
        require(output["frozen"] == pins["frozen"])
        pool, _ = shards(folder, name, output["index"], records[name])
        for arm in filters.ARMS:
            predictions = reproduce(models[arm], pool[arm])
            require(identical(predictions, output["results"][arm]))
            observed[arm, name] = measure(
                records[name],
                baseline["scores"][name],
                predictions,
                pool[arm],
                limits[arm],
                parts.get(name),
            )
            print(arm, name, "reproduced", len(predictions), flush=True)
    return dict(
        pins=pins,
        baseline=replay.BASE,
        limits=limits,
        unit="camera sequence",
        incident_metrics=None,
        results={
            arm: results(observed[arm, "timeline"], observed[arm, "days"])
            for arm in filters.ARMS
        },
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("folder", type=Path)
    for item in ("frozen", "timeline", "days"):
        cli.add_argument("--" + item, required=True)
    args = cli.parse_args()
    pins = dict(frozen=args.frozen, timeline=args.timeline, days=args.days)
    print(
        "result",
        seal(args.folder / "result.json", compare(args.root, args.folder, pins)),
    )
