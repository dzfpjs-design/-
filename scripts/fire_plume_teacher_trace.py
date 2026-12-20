"""Post-hoc localization audit. Labels are used only after the predictions are frozen."""

import cv2
import numpy as np
import torch

from scripts import fire_plume_quality_replay as replay
from scripts.fire_micro_peaks import _neighbors, _peaks
from scripts.fire_plume_context import _iou
from scripts.fire_refine_data import require, checked, read
from scripts.fire_refine_metrics import _located
from generic_agents.fire_watch_focus import compact

networks = replay.detector


def maxima(scores):
    # Follow the historical decoder's rule for connected flat maxima, including ties.
    high = _neighbors(scores)
    keep = scores >= high
    ids = np.flatnonzero(keep)
    if np.any(scores == high):
        _, labels = cv2.connectedComponents(keep.astype(np.uint8), connectivity=8)
        touch = keep & (scores == _neighbors(np.where(keep, -np.inf, scores)))
        groups, first = np.unique(labels.ravel()[ids], return_index=True)
        ids = ids[np.sort(first[~np.isin(groups, labels[touch])])]
    order = ids[np.argsort(-scores.ravel()[ids], kind="stable")]
    require(np.array_equal(_peaks(scores), order[:20]))
    return order


def geometry(frame):
    require(frame.ndim == 3 and frame.shape[0] == 6 and np.isfinite(frame).all())
    _, h, w = frame.shape
    heat, dx, dy, sw, sh, q = frame
    score = -np.logaddexp(0.0, -heat) - np.logaddexp(0.0, -q)
    y, x = np.indices((h, w))
    x = np.clip(x + 0.5 + dx.clip(-3, 3), 0, w)
    y = np.clip(y + 0.5 + dy.clip(-3, 3), 0, h)
    a, b = [
        np.exp(z.astype(float).clip(-4, 4)) * networks.ANCHOR / (2 * networks.STRIDE)
        for z in (sw, sh)
    ]
    boxes = np.clip(
        np.stack([(x - a) / w, (y - b) / h, (x + a) / w, (y + b) / h], axis=-1), 0, 1
    )
    return score, boxes.reshape(-1, 4)


def trace(frame, truth, expected):
    scores, boxes = geometry(frame)
    order = maxima(scores)
    require(networks.decode(frame, 20)["quality"] == expected)
    require(
        np.allclose(boxes[order[:20]], [v["box"] for v in expected], rtol=0, atol=1e-12)
    )
    overlap = _iou(boxes, np.array(truth))
    # Recheck decimal boundary cases with the same compact display and IoU rules.
    good = np.zeros(len(boxes), dtype=bool)
    for j in np.flatnonzero(overlap >= 0.5 - 1e-10):
        good[j] = _located(compact(boxes[j].tolist()), [truth])
    rank = next((int(k) + 1 for k in np.flatnonzero(good[order])), None)
    retained = next(
        (j for j, p in enumerate(expected, 1) if _located(compact(p["box"]), [truth])),
        None,
    )
    require((rank if rank and rank <= 20 else None) == retained)
    return dict(
        grid=bool(good.any()),
        best=float(np.max(overlap)),
        peak=rank,
        best_peak=float(np.max(overlap[order])),
        first=float(overlap[order[0]]),
        score=expected[0]["score"],
        match_score=float(np.exp(float(scores.ravel()[order[rank - 1]])))
        if rank
        else None,
    )


@torch.inference_mode()
def maps(args, models):
    """Reproduce inference in the same batch positions. No label selects a crop or a box."""
    key = "timeline"
    dataset = replay.data
    path, suffix, rows, meta, old = dataset.split(*args[:-1], key)
    refs = dataset.sources(rows, meta, old)
    items = read(
        args[4] / "cache" / key, "features", dataset.references(args[3], "mps")[2][key]
    )["items"]

    def image(i):
        if refs[i]:
            return replay.source.restore(path, suffix, rows, refs, meta, items, i)
        row = rows[i]
        return networks.current(
            checked(path / (row["digest"] + suffix), row["watch"]), row["size"]
        )

    labels = dataset.fit.report.source(args[0])[key]
    dataset.fit.aligned(rows, labels)
    zero = dataset.fit.report.earliest(labels)
    wanted = {
        i
        for i, r in enumerate(labels)
        if r["box"]
        and r["box_status"] == "annotated"
        and 0 <= r["stamp"] - zero[r["event"]] <= 60
    }
    require(len(wanted) == 25)
    for start in sorted({i // 8 * 8 for i in wanted}):
        ids = range(start, min(start + 8, len(rows)))
        raw = torch.from_numpy(np.stack([image(i) for i in ids])).to("mps")
        modes = torch.tensor([bool(refs[i]) for i in ids], device="mps")
        x = networks.encode(raw, modes)
        outputs = {name: net(x).cpu().numpy() for name, net in models.items()}
        for i in ids:
            if i in wanted:
                yield i, labels[i], {name: v[i - start] for name, v in outputs.items()}


def funnel(cases, method):
    # Use sets so two annotated frames of one event cannot count twice.
    steps = {
        k: set()
        for k in (
            "annotated",
            "usable",
            "free",
            "grid",
            "peak",
            "top20",
            "first",
            "shown",
        )
    }
    for item in cases:
        r = item["methods"][method]
        for step, condition in zip(
            steps,
            (
                True,
                item["ready"],
                item["allowed"],
                r["grid"],
                r["peak"] is not None,
                r["peak"] and r["peak"] <= 20,
                r["peak"] == 1,
                r["shown"],
            ),
            strict=True,
        ):
            if not condition:
                break
            steps[step].add(item["event"])
    return {key: sorted(events) for key, events in steps.items()}
