"""Bounded geometry regression on an unchanged set of visible development hints."""

import argparse
from pathlib import Path
from collections import Counter

import numpy as np

from generic_agents.fire_watch_focus import compact
from generic_agents.smoke_sequence import _aligned
from scripts import fire_plume_context as rank
from scripts import fire_plume_context_eval as replay
from scripts import fire_plume_context_fit as fit
from scripts.fire_plume_context_review import EVALUATION
from scripts.fire_scene_candidates import read, require, seal
from scripts.fire_refine_metrics import _located, evaluate


def apply(box, residual):
    """An uncertain or overly large change leaves the original geometry alone."""
    old = compact(box)
    v = np.asarray(residual, dtype=float)
    require(old is not None and v.shape == (4,) and np.isfinite(v).all())
    if not v.any() or np.max(np.abs(v)) > 20:
        return old
    left, t, r, b = old
    w, h = r - left, b - t
    cx, cy = (left + r) / 2 + v[0] * w, (t + b) / 2 + v[1] * h
    dx, dy = w * np.exp(v[2]) / 2, h * np.exp(v[3]) / 2
    candidate = compact(np.clip([cx - dx, cy - dy, cx + dx, cy + dy], 0, 1).tolist())
    return candidate if candidate and _located(candidate, [old]) else old


def adjust(row, method, proposed):
    old = row[method]
    prior = old["extra"]
    require(not (row["current"] and prior))
    require(old["total"] == (row["current"] or prior))
    if not prior or proposed is None:
        return dict(old)
    require(old["ready"] and compact(proposed) and _located(prior, [proposed]))
    return dict(extra=proposed, total=proposed, ready=True)


def offsets(boxes, refs):
    """Translate relative to the source width and height, scale in log space."""
    a, b = boxes[:, :2], boxes[:, 2:]
    start, end = refs[..., :2], refs[..., 2:]
    size = b - a
    return np.column_stack(
        ((start + end - a - b) / (2 * size), np.log((end - start) / size))
    )


def design(picks):
    # Compare each detector with its own local refinement. No time, site or label inputs.
    regions = np.asarray(fit.positions(picks))
    other = regions.reshape(-1, 2, 4)[:, ::-1, :].reshape(-1, 4)
    spatial = rank._spatial(rank._read(picks))
    return np.column_stack((spatial, offsets(regions, other).clip(-2, 2)))


def learn(rows, predictions):
    zero = fit.report.earliest(rows)
    groups, X, Y = [], [], []
    exposure = Counter()
    for row, picks in zip(rows, predictions, strict=True):
        require(row["split"] == "train")
        if not row["box"] or not picks:
            continue
        event = row["event"]
        step = int(row["stamp"] - zero[event] >= 60)
        keep = [
            i
            for i, box in enumerate(fit.positions(picks))
            if compact(box) and _aligned(box, row["box"], 0.1)
        ]
        if not keep:
            continue
        X.append(design(picks)[keep])
        Y.append(
            offsets(np.asarray(fit.positions(picks))[keep], np.asarray(row["box"]))
        )
        groups.append((step, event))
        exposure[step] += 1
    # Equal mass for early/later, then for each event, then frame and hypothesis.
    require(set(exposure) == {0, 1})
    counts = Counter(groups)
    events = Counter(step for step, _ in counts)
    weights = np.concatenate(
        [
            np.full(len(x), 0.5 / (events[key[0]] * counts[key] * len(x)))
            for key, x in zip(groups, X, strict=True)
        ]
    )
    x = np.vstack(X)
    y = np.vstack(Y)
    require(
        np.isfinite(x).all() and np.isfinite(y).all() and abs(weights.sum() - 1) < 1e-9
    )
    center = weights @ x
    scale = np.sqrt(weights @ (x - center) ** 2).clip(0.1)
    z = np.column_stack((np.ones(len(x)), ((x - center) / scale).clip(-4, 4)))
    # Fixed robust regression. Downweight target outliers separately per coordinate.
    params = np.zeros((z.shape[1], 4))
    penalty = np.eye(z.shape[1]) * 0.04
    penalty[0, 0] = 0.001
    for _ in range(12):
        residual = np.abs(z @ params - y)
        adjusted = weights[:, None] * np.minimum(
            1, np.array([0.12, 0.12, 0.2, 0.2]) / np.maximum(1e-9, residual)
        )
        for j in range(4):
            design_t = z.T * adjusted[:, j]
            params[:, j] = np.linalg.solve(design_t @ z + penalty, design_t @ y[:, j])
    require(np.isfinite(params).all())
    return dict(
        center=center.tolist(),
        scale=scale.tolist(),
        weights=params.tolist(),
        samples=len(x),
        frames=[exposure[i] for i in range(2)],
        events=[events[i] for i in range(2)],
    )


def estimate(model, picks):
    features = (design(picks) - model["center"]) / model["scale"]
    params = np.asarray(model["weights"])
    y = features.clip(-4, 4) @ params[1:] + params[0]
    require(np.isfinite(y).all())
    return y


def train(root, encoded, archive, output):
    rows = fit.report.datasets(root, encoded)["train"][1]
    labels = fit.report.source(root)["train"]
    fit.aligned(rows, labels)
    predictions = fit.training(output / "train", rows, archive)
    model = learn(labels, predictions)
    print(model["samples"], model["frames"], model["events"])
    return seal(
        output / "residual.json",
        dict(
            development_only=True,
            model=model,
            train=fit.TRAIN,
            code=fit.code(
                "fire_plume_residual", "fire_plume_context_fit", "fire_plume_context"
            ),
        ),
    )


def revise(rows, predictions, model, rankers):
    features = fit.features(rows, predictions)
    for row, picks, x in zip(rows, predictions, features, strict=True):
        updates = estimate(model, picks) if picks else []
        for method in fit.ARMS:
            original = row[method]["extra"]
            for mode in ("size", "both"):
                proposed = None
                if original:
                    # A tie between identical boxes must use the actual ranker's index.
                    index = int(rank.logits(rankers[method]["model"], x).argmax())
                    require(original == fit.positions(picks)[index])
                    shift = updates[index].copy()
                    if mode == "size":
                        shift[:2] = 0.0
                    proposed = apply(original, shift)
                row[method + "_" + mode] = adjust(row, method, proposed)


def opportunity(rows, predictions, model):
    """Apply identical corrections to every proposal after fixing the displayed decisions."""
    cases = []
    for row, picks in zip(rows, predictions, strict=True):
        if not row["boxes"] or not 0 <= row["lag"] <= 60:
            continue
        available = fit.positions(picks)
        changes = estimate(model, picks) if picks else []
        allowed = [
            (box, shift)
            for box, shift in zip(available, changes, strict=True)
            if compact(box)
        ]
        pools = {
            "original": [box for box, _ in allowed],
            "both": [apply(box, shift) for box, shift in allowed],
            "size": [apply(box, [0.0, 0.0, *shift[2:]]) for box, shift in allowed],
        }
        cases.append(
            dict(
                event=row["event"],
                stamp=row["stamp"],
                lag=row["lag"],
                **{
                    k: any(_located(box, row["boxes"]) for box in pool)
                    for k, pool in pools.items()
                },
            )
        )
    return cases


def proof(records, methods):
    # No reference boxes have been used to choose which frames get extra hints.
    windows = {}
    for name, rows in records.items():
        for key in methods:
            src = key.split("_")[0]
            require(
                all(
                    (
                        a[src]["ready"] == a[key]["ready"]
                        and bool(a[src]["extra"]) == bool(a[key]["extra"])
                        and bool(a[src]["total"]) == bool(a[key]["total"])
                    )
                    for a in rows
                )
            )
        if name == "days":
            continue
        hits = {
            k: {i for i, a in enumerate(rows) if _located(a[k]["total"], a["boxes"])}
            for k in methods
        }
        changes = {}
        for key in methods:
            base = key.split("_")[0]
            changes[key] = dict(
                revised=sum(r[key]["extra"] != r[base]["extra"] for r in rows),
                changed_at_onset=sum(
                    r[key]["extra"] != r[base]["extra"]
                    and bool(r["boxes"])
                    and 0 <= r["lag"] <= 60
                    for r in rows
                )
                if name == "timeline"
                else None,
                gained=sorted(hits[key] - hits[base]),
                lost=sorted(hits[base] - hits[key]),
            )
            if name == "timeline":
                changes[key]["first_minute"] = sorted(
                    {rows[i]["event"] for i in hits[key] if 0 <= rows[i]["lag"] <= 60}
                )
        windows[name] = changes
    return windows


def score(root, encoded, site_dir, previous, micro, archive, output, pin):
    card = read(output, "residual", pin)
    require(
        card["code"]
        == fit.code(
            "fire_plume_residual", "fire_plume_context_fit", "fire_plume_context"
        )
        and card["train"] == fit.TRAIN
        and card["development_only"] is True
    )
    reference = read(output, "evaluation", EVALUATION)
    require(
        reference["scripts"]
        == fit.code("fire_scene_candidates", "fire_plume_context_eval")
    )
    snapshot = read(output, "rank", reference["model"])
    require(
        snapshot["code"] == fit.code("fire_plume_context", "fire_plume_context_fit")
    )
    models = snapshot["arms"]
    methods = [name + suffix for name in fit.ARMS for suffix in ("", "_size", "_both")]
    outcomes = {}
    groups = fit.report.datasets(root, encoded)
    groups["additional"] = site_dir / "comparison", fit.report.extra(site_dir, groups)
    for device, key in (("mps", "initial"), ("cpu", "recomputed")):
        original, _, records, predictions = replay._run(
            root, encoded, site_dir, previous, micro, archive, models, device
        )
        require(original == reference[key])
        for name, rows in records.items():
            values = (
                predictions
                if name == "timeline"
                else fit.scores_for(name, groups[name][1], micro, archive, device)[
                    "monitor"
                ]
            )
            revise(rows, values, card["model"], models)
        changes = proof(records, methods)
        data = evaluate(records, methods)
        for section in (
            "early",
            "inclusive",
            "timeline",
            "additional",
            "before",
            "days",
        ):
            for arm in fit.ARMS:
                require(
                    data[section]["methods"][arm] == original[section]["methods"][arm]
                )
        cases = opportunity(records["timeline"], predictions, card["model"])
        require(len(cases) == reference["coverage"]["windows"]["inclusive"]["frames"])
        outcomes[device] = dict(metrics=data, changes=changes, opportunity=cases)
    return seal(
        output / "residual-evaluation.json",
        dict(
            development_only=True,
            acceptance=False,
            source=EVALUATION,
            weights=pin,
            outcomes=outcomes,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in (
        "root",
        "encoded",
        "site_dir",
        "previous",
        "micro",
        "archive",
        "output",
    ):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--score", dest="pin")
    args = parser.parse_args()
    if args.pin:
        print(score(**vars(args)))
    else:
        print(train(args.root, args.encoded, args.archive, args.output))
