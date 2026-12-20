"""Post-score attribution only. Never use labels to select a candidate or operate an alarm."""

import argparse

import cv2
import numpy as np
import torch

from scripts import fire_plume_scale_assess as scoring
from scripts import fire_plume_scale as scale
from scripts.fire_plume_context import _iou
from scripts.fire_refine_data import read, code, seal, require
from scripts.fire_refine_metrics import _located
from scripts.fire_site_fit import normalize

SCORED = "0878d305290fa2417801cd6732e71a835ab9f08ade9d7d59da81f4f84d9ca3ef"


def trace(frame, truth, expected):
    """Find the raw grid ceiling and first compatible local maximum before truncation."""
    require(frame.ndim == 3 and frame.shape[0] == 5 and np.isfinite(frame).all())
    _, height, width = frame.shape
    heat = frame[0]
    decoder = scale.decoder
    top = decoder._peaks(heat)
    require(len(expected) <= len(top) and len(expected) > 0)
    for i, point in enumerate(expected):
        require(decoder._prediction(frame, top[i]) == point)
    # Resolve flat regions before ordering the full list, then compare its
    # prefix against the frozen decoder. Lower borders with a higher adjacent
    # cell do not qualify as maxima, including the rest of their plateau.
    high = decoder._neighbors(heat)
    keep = heat >= high
    ids = np.flatnonzero(keep)
    if np.any(heat == high):
        _, components = cv2.connectedComponents(keep.astype(np.uint8), connectivity=8)
        touches = keep & (heat == decoder._neighbors(np.where(keep, -np.inf, heat)))
        groups, first = np.unique(components.ravel()[ids], return_index=True)
        ids = ids[np.sort(first[~np.isin(groups, components[touches])])]
    ids = ids[np.argsort(-heat.ravel()[ids], kind="stable")]
    require(np.array_equal(ids[:20], top))
    dy, dx = np.indices((height, width))
    p = frame.astype(float)
    cx = (dx + 0.5 + p[1].clip(-0.5, 0.5)) / width
    cy = (dy + 0.5 + p[2].clip(-0.5, 0.5)) / height
    half = decoder.ANCHOR / (2 * decoder.STRIDE)
    rw = np.exp(p[3].clip(-4, 4)) * half / width
    rh = np.exp(p[4].clip(-4, 4)) * half / height
    rectangles = (
        np.stack([cx - rw, cy - rh, cx + rw, cy + rh], -1).clip(0, 1).reshape(-1, 4)
    )
    overlap = _iou(rectangles, np.asarray(truth))

    # Test the inclusive boundary with the actual decoder and decimal rule.
    def matches(index):
        return _located(decoder._prediction(frame, index)["box"], [truth])

    hit = next(
        (
            int(j) + 1
            for j in np.flatnonzero(overlap[ids] >= 0.5 - 1e-10)
            if matches(ids[j])
        ),
        None,
    )
    best = int(overlap.argmax())
    x, y, r, b = truth
    inside = (x <= cx) & (cx <= r) & (y <= cy) & (cy <= b)
    center = np.flatnonzero(inside.ravel()[ids])
    return dict(
        raw_max=round(float(overlap[best]), 5),
        grid_hit=matches(best),
        peak_max=round(float(overlap[ids].max()), 5),
        first_peak=hit,
        first_center=int(center[0]) + 1 if len(center) else None,
        retained=any(_located(v["box"], [truth]) for v in expected),
    )


@torch.inference_mode()
def run(args):
    root, _, site, micro, archive, _, out = args
    scored = read(out, "evaluation", SCORED)
    require(
        scored["model"] == scoring.MODEL
        and scored["inputs"] == scoring.PINS
        and scored["code"] == code("fire_plume_scale_assess")
    )
    name = "timeline"
    folder, suffix, rows, meta, scores = scale.data.split(*args[:-1], name)
    labels = scale.data.fit.report.source(root)[name]
    scale.data.fit.aligned(rows, labels)
    refs = scale.data.sources(rows, meta, scores)
    pins = read(
        archive / "cache" / name,
        "features",
        scale.frozen.references(micro, "mps")[2][name],
    )["items"]
    net = (
        scale.frozen.candidates(site / "training", scale.frozen.BASE, "mps")["history"][
            0
        ]
        .eval()
        .to("mps")
    )
    zero = scale.data.fit.report.earliest(labels)
    cases = {
        (x["group"], x["stamp"]): x for x in scored["inventory"] if 0 <= x["lag"] <= 60
    }
    require(len(cases) == 25)
    evidence = []
    for i, (row, picks, pair) in enumerate(
        scale.predictions(args, name, scoring.PINS[name])
    ):
        mark = labels[i]
        lag = row["stamp"] - zero[mark["event"]]
        if not mark["box"] or not 0 <= lag <= 60:
            continue
        prior = cases.pop((row["group"], row["stamp"]))
        require(prior["lag"] == lag and prior["event"] == mark["event"])
        frame = scale.restore(folder, suffix, rows, refs, meta, pins, i)
        require(prior["ready"] == (frame is not None))
        views = {}
        if frame is not None:
            base = [dict(score=p["source"], box=p["original"]) for p in picks]
            for size, expected in zip((1, *scale.SCALES), (base, *pair), strict=True):
                target = (int(size * scale.data.site.W), int(size * scale.data.site.H))
                mode = cv2.INTER_AREA if size < 1 else cv2.INTER_LINEAR
                inp = (
                    frame
                    if size == 1
                    else cv2.resize(frame, target, interpolation=mode)
                )
                dense = (
                    net(normalize(torch.from_numpy(inp[None]).to("mps"), "history"))[0]
                    .cpu()
                    .numpy()
                )
                views[str(size)] = trace(dense, mark["box"], expected)
        evidence.append(dict(**prior, views=views, prior_frames=len(meta[i][0])))
    require(not cases)
    print(
        "trace",
        seal(
            out / "trace.json",
            dict(
                code=code("fire_plume_scale_trace"),
                evaluation=SCORED,
                posthoc=True,
                development_only=True,
                rows=evidence,
            ),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    scale.data.paths(parser)
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    run(tuple(vars(parser.parse_args()).values()))
