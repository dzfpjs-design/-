"""Train comparable classifiers on identical corrected proposals before any scoring."""

import argparse
from collections import defaultdict

import numpy as np
from scipy.optimize import minimize

from scripts import fire_veil_data as data
from scripts import fire_plume_context as rank
from scripts.fire_refine_metrics import _located
from scripts.fire_refine_data import code, read, seal, require

PINS = {
    "valid": "afaafbe89245dbbe500469f69348b788ac2270d141dda3be4ba9e41ef7425056",
    "train": "a59c899609ba89d0443c90243a1f280caa6807acfb37343bc51b68aedcec8397",
    "timeline": "2705b7790926d8f0e05fb580f6da8d1d54e825c31348932bcef5ba018bfe87ee",
    "additional": "ab6bb19e28aff27140ee4ac6d72ff050a1b3a991f09ed770c0b10953c83985d4",
    "days": "19f52d171e21647f397f0dcb491dd8d24abfd2fef718825428dfc9b228e5df08",
    "near": "31ff56e67621368c7630a85021afc6f420b82ff4d06324d489823b8d6bf63d91",
    "coast": "d3d4d1efc281e80cf38e70bf9c0a4d3c495675a18a79cf34bd3408b6fda8a8ef",
    "reserved": "00f30ed14dcbc333a13f00f47b341e8794da632f6c58cabbc571aae98d387a4b",
    "ihvy-n": "cddca3cebaa0fefeffdb494772a7b2c77f1fffeae4accb3f92ede04fa37db39b",
    "chino-n": "a4cef2ee1459fbe3fe0bea75c0ccdbbb308cb3798bf66d0ba32551797c85368f",
    "signal-n": "30dfab961210a3c3a4b3d5f4c05110afaa463b26f8c12669ff6758e9308e8fcd",
    "sedgwick-n": "b6c5159121a6f814bc72355e242f487b0579d9694dc981ea89137cc5a861f3d3",
}
# Fixed ablations. All arms see the same boxes and use the same split and loss.
WIDTHS = {"spatial": 19, "color": 58, "motion": 71}
LIMIT_EPS = 1e-5


def stream(args, name):
    _, _, rows, _, values = data.split(*args[:-1], name)
    maps = data.load(args[-1], name, rows, PINS[name])
    state = read(args[-2], "residual", data.WEIGHTS)
    for r, picks, array in zip(rows, values, maps, strict=True):
        if not picks:
            yield r, [], np.empty((0, 71))
            continue
        boxes = data.proposals(picks, state["model"])
        metadata = rank._spatial(rank._read(picks))
        yield r, boxes, np.column_stack((metadata, array))


def samples(items, labels):
    """Each event has the same mass within one period. Unknown images are not negatives."""
    zero = data.fit.report.earliest(labels)
    buckets = [defaultdict(list) for _ in range(3)]
    for (row, boxes, x), label in zip(items, labels, strict=True):
        require(
            label["split"] == "train"
            and row["digest"] == label["digest"]
            and row["group"] == label["group"]
            and row["stamp"] == label["stamp"]
        )
        if not boxes:
            continue
        event = label["event"]
        lag = row["stamp"] - zero[event]
        if label["box"]:
            require(lag >= 0)
            target = np.array(
                [
                    _located(box, [label["box"]]) and bool(data.boundary.compact(box))
                    for box in boxes
                ]
            )
            if not target.any():
                continue
            # Pairwise terms prefer a labeled region to an alternative on the same photo.
            # The other proposals on a fire photo are not labeled as clear.
            rivals = ~target
            if not rivals.any():
                continue
            buckets[int(lag >= 60)][event].append((x[target], x[rivals]))
        elif lag <= -300:
            buckets[2][event].append((x, None))
    features, labels_out, weights, contrasts, pair_weight = [], [], [], [], []
    counts = []
    for index, events in enumerate(buckets):
        require(bool(events))
        counts.append([len(events), sum(map(len, events.values()))])
        for group in events.values():
            w = (0.25 if index != 2 else 0.5) / len(events) / len(group)
            for batch, rivals in group:
                features.append(batch)
                labels_out.extend([float(index != 2)] * len(batch))
                weights.extend([w / len(batch)] * len(batch))
                if rivals is not None:
                    contrasts.append(
                        (batch[:, None] - rivals[None]).reshape(-1, batch.shape[1])
                    )
                    n = len(batch) * len(rivals)
                    pair_weight.extend([w / n] * n)
    return (
        np.vstack(features),
        np.array(labels_out),
        np.array(weights),
        np.vstack(contrasts),
        np.array(pair_weight),
    ), counts


def solve(features, labels, weights, pairs, pair_weights, width):
    """One regularized likelihood and pairwise ranking loss across all ablations."""
    require(
        width in WIDTHS.values()
        and np.isclose(weights.sum(), 1)
        and np.isclose(pair_weights.sum(), 0.5)
    )
    x = features[:, :width]
    # Standardization sees only training observations.
    center = weights @ x
    scale = np.sqrt(weights @ ((x - center) ** 2)).clip(0.1)
    z = np.column_stack((np.ones(len(x)), ((x - center) / scale).clip(-5, 5)))
    contrast = (pairs[:, :width] / scale).clip(-5, 5)
    require(np.isfinite(z).all() and np.isfinite(contrast).all())

    def loss(t):
        a, b = z @ t, contrast @ t[1:]
        p = 1 / (1 + np.exp(-a.clip(-60, 60)))
        penalty = 0.012 * t[1:]
        score = (
            weights @ (np.logaddexp(0, a) - labels * a)
            + pair_weights @ np.logaddexp(0, -b)
            + 0.5 * t[1:] @ penalty
        )
        derivative = z.T @ (weights * (p - labels))
        derivative[1:] += penalty - contrast.T @ (
            pair_weights / (1 + np.exp(b.clip(-60, 60)))
        )
        return score, derivative

    out = minimize(
        loss,
        np.zeros(width + 1),
        jac=True,
        method="L-BFGS-B",
        options={"ftol": 1e-12, "gtol": 1e-7, "maxiter": 300},
    )
    require(out.success and np.isfinite(out.x).all())
    return dict(mean=center.tolist(), scale=scale.tolist(), weights=out.x.tolist())


def train(args):
    require(
        data.code("fire_plume_context", "fire_plume_context_fit")
        == read(args[-2], "rank", data.replay.MODEL)["code"]
    )
    marks = data.fit.report.source(args[0])
    arrays, counts = samples(stream(args, "train"), marks["train"])
    valid = list(stream(args, "valid"))
    data.fit.aligned([r for r, _, _ in valid], marks["valid"])
    models = {}
    for name, width in WIDTHS.items():
        model = solve(*arrays, width)
        limit = data.fit.calibration(marks["valid"], [x for _, _, x in valid], model)
        models[name] = dict(model=model, **limit)
    print("groups and frames", counts, flush=True)
    print(
        seal(
            args[-1] / "models.json",
            dict(
                models=models,
                counts=counts,
                development_only=True,
                policy=data.signature(),
                code=code("fire_veil_fit"),
                train=PINS["train"],
                valid=PINS["valid"],
            ),
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    data.paths(parser)
    train(tuple(vars(parser.parse_args()).values()))
