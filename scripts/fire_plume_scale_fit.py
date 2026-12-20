"""Same budget for multiple search scales. Fit only on training incidents before replay."""

import argparse

import numpy as np

from scripts import fire_plume_context as rank
from scripts import fire_plume_scale as scale
from scripts import fire_veil_fit as fitter
from scripts.fire_refine_data import read, code, seal, require

FITTING = {
    "train": "59263b0649a4f10000ea1b113d39d591bfb0bd1d0fdbce9fd90c8edf7374a335",
    "valid": "7a13790a7c1d5cf06dd9e98c3e89085ca0a74f9c640d843af4eeb81c20b971e9",
}
WIDTHS = {"scale": 19, "support": 58}


def support(view, source, sequence, confidence, xyxy, logsize):
    # Exclude the same peak at the same scale, including its alternative shape.
    different = (source[:, None] != source[None, :]) | (
        sequence[:, None] != sequence[None, :]
    )
    eligible = (source[None, :] == view) & different
    overlap = rank._iou(xyxy[:, None], xyxy[None, :]) * eligible
    size = xyxy[:, 2:] - xyxy[:, :2]
    centers = xyxy[:, :2] + size * 0.5
    dxy = (centers[:, None] - centers[None, :]) / np.maximum(
        size[:, None], size[None, :]
    )
    near = np.exp(-4 * (dxy * dxy).sum(2)) * eligible
    similar = np.exp(-np.abs(logsize[:, None] - logsize[None, :]).sum(axis=2)) * near
    k = near.argmax(1)
    delta = (logsize - logsize[k]).clip(-3, 3)
    close = near.max(1)
    match = overlap.max(1)
    p = confidence[None, :]
    return np.column_stack(
        (
            close,
            match,
            similar.max(1),
            delta * close[:, None],
            (near * p).max(1),
            (overlap * p).max(1),
            (similar * p).max(1),
            (near * p).sum(1),
            (overlap * p).sum(1),
            (match > 0.2),
            (match > 0.5),
            close * (confidence - confidence[k]),
        )
    )


def features(picks, pair, residual):
    if not picks:
        require(not pair)
        return [], np.empty((0, 58))
    require(
        len(picks) == 20 and len(pair) == 2 and all(1 <= len(v) <= 10 for v in pair)
    )
    # Reserve half the slots for the existing strongest peaks and their alternative shapes.
    original = picks[:10]
    # Residual features include original within-view ranks and medians.
    # Retain those from the full native view, then allocate the ten slots.
    boxes = scale.data.proposals(picks, residual)[:20]
    scores = [r["source"] for r in original for _ in range(2)]
    aux = [r["score"] for r in original for _ in range(2)]
    source = [0] * 20
    seq = [i // 2 for i in range(20)]
    for view, points in enumerate(pair, 1):
        for j, point in enumerate(points):
            boxes.append(point["box"])
            source.append(view)
            scores.append(point["score"])
            aux.append(point["score"])
            seq.append(j)
    n = len(boxes)
    require(n <= 40)
    source = np.array(source)
    seq = np.array(seq)
    probability = np.array(scores)
    score = rank._logit(probability)
    refinement = rank._logit(np.array(aux))
    xyxy = np.array(boxes)
    size = xyxy[:, 2:] - xyxy[:, :2]
    require((size > 0).all())
    logsize = np.log(size)
    chosen = (np.arange(n) % 2) * (source == 0)
    same = source[:, None] == np.arange(3)
    high = np.array([score[mask].max() for mask in same.T])[source]
    median = np.array([np.median(score[mask]) for mask in same.T])[source]
    own = np.column_stack(
        (
            score,
            refinement,
            refinement - score,
            chosen,
            same,
            seq / 10,
            logsize,
            np.abs(logsize[:, 0] - logsize[:, 1]),
            score - high,
            score - median,
            median,
            high,
            probability,
            np.array(aux),
            refinement - refinement.max(),
            ((xyxy[:, :2] == 0) | (xyxy[:, 2:] == 1)).any(1),
        )
    )
    require(own.shape == (n, 19))
    x = np.column_stack(
        [own, *[support(i, source, seq, probability, xyxy, logsize) for i in range(3)]]
    )
    require(x.shape == (n, 58) and np.isfinite(x).all())
    return boxes, x


def stream(args, name, pin):
    prior = read(args[-2], "residual", scale.data.WEIGHTS)
    require(
        prior["code"]
        == code("fire_plume_residual", "fire_plume_context_fit", "fire_plume_context")
    )
    for row, old, pair in scale.predictions(args, name, pin):
        boxes, x = features(old, pair, prior["model"])
        yield row, boxes, x


def policy():
    return dict(
        inputs=scale.signature(),
        training=FITTING,
        arms=WIDTHS,
        code=code(
            "fire_plume_scale_fit",
            "fire_plume_context",
            "fire_plume_context_fit",
            "fire_veil_fit",
            "fire_plume_residual",
            "fire_refine_metrics",
        ),
    )


def train(args):
    labels = scale.data.fit.report.source(args[0])
    arrays, counts = fitter.samples(
        stream(args, "train", FITTING["train"]), labels["train"]
    )
    valid = list(stream(args, "valid", FITTING["valid"]))
    scale.data.fit.aligned([r for r, _, _ in valid], labels["valid"])
    models = {}
    for name, width in WIDTHS.items():
        model = fitter.solve(*arrays, width)
        threshold = scale.data.fit.calibration(
            labels["valid"], [x for _, _, x in valid], model
        )
        models[name] = dict(model=model, **threshold)
    print("training groups and frames", counts, flush=True)
    print(
        "model",
        seal(
            args[-1] / "models.json",
            dict(models=models, counts=counts, policy=policy(), development_only=True),
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    scale.data.paths(parser)
    train(tuple(vars(parser.parse_args()).values()))
