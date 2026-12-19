"""Same-view local contrast augmentation. Training inputs only, never field observations."""

from functools import lru_cache
import json

import cv2
import numpy as np

from scripts.fire_site_data import (
    H,
    W,
    SHAPE,
    align_map,
    anchored,
    checked,
    checksum,
    delta,
    detail,
    geometry,
    normalize,
    require,
    stationary,
)


def plan(rows, arrays, pairs, background):
    """Choose three earlier, clean, registered examples. No calibration or test donors."""
    require(len(rows) == len(arrays) and all(row["split"] == "train" for row in rows))
    clean = set(background)
    for i, candidates in sorted(pairs.items()):
        if len(candidates) < 3:
            continue
        src = rows[i]
        require(src["box"] and src["t"] >= 0 and arrays[i] is not None)
        l, t, r, b = np.asarray(src["box"]) * [W, H, W, H]
        w, h = r - l, b - t
        if min(w, h) < 6 or max(w, h) > 260 or min(l, t, W - r, H - b) < 5:
            continue
        # Newest clean donor minus an intermediate clean donor is the sham.
        # Neither donor appears in the target's past history.
        donors = candidates[:3]
        previous = src["stamp"]
        for j, dx, dy in donors:
            old = rows[j]
            require(j in clean and not old["box"] and arrays[j] is not None)
            require(all(old[k] == src[k] for k in ("event", "group", "site", "size")))
            require(old["stamp"] < previous and src["digest"] != old["digest"])
            require(all(type(v) is int and abs(v) <= 20 for v in (dx, dy)))
            previous = old["stamp"]
        margin = max(2, round(min(w, h) * 0.20))
        left, top = int(l) - margin, int(t) - margin
        right, bottom = int(np.ceil(r)) + margin, int(np.ceil(b)) + margin
        offsets = [[i, 0, 0], *[list(v) for v in donors]]
        if any(
            not (0 <= left - x < right - x <= W and 0 <= top - y < bottom - y <= H)
            for _, x, y in offsets
        ):
            continue
        # Original apparent centre, detector-input pixels. Do not shrink the view.
        shape = (bottom - top, right - left)
        factor = max(0.33, 3 / min(w, h))
        reduced = [round(d * factor) for d in shape]
        yield dict(
            ids=offsets, extent=[left, top, right, bottom], margin=margin, small=reduced
        )


def softened(diff, margin):
    """Remove local exposure offsets using the outer ring. Taper the crop edges."""
    h, w, c = diff.shape
    require(margin >= 2 and 2 * margin < min(h, w) and c == 2)
    y, x = np.ogrid[:h, :w]
    d = np.minimum(np.minimum(y, h - 1 - y), np.minimum(x, w - 1 - x))
    residual = diff - np.median(diff[d == 0], axis=0)
    a = np.minimum(1.0, d / margin)
    return (residual * (a * a * (3 - 2 * a))[:, :, None]).astype(np.float32)


def combine(base, old, patch, place):
    left, top, right, bottom = place
    clean = base[:, :, :2].copy()
    require(
        base.shape == SHAPE
        and len(old) == 3
        and patch.shape == (bottom - top, right - left, 2)
    )
    canvas = clean[top:bottom, left:right]
    canvas[:] = np.clip(np.rint(canvas + patch), 0, 255).astype(np.uint8)
    y = clean[:, :, 0]
    edge = detail(y)
    return np.dstack(
        [
            clean,
            delta(y, cv2.blur(y, (11, 11)), 4),
            edge,
            *(normalize(y, ref) for ref in old),
            delta(edge, detail(old[-1]), 12),
        ]
    )


def targets(box, area, offset, side):
    """Map pixel edges through exactly the same resize and integer placement as the paste."""
    l, t, r, b = area
    dx, dy = offset
    h, w = side
    x = l - dx + (r - l - w) // 2
    y = t - dy + (b - t - h) // 2
    edges = np.asarray(box) * [W, H, W, H]
    projected = (edges - [l, t, l, t]) * ([w / (r - l), h / (b - t)] * 2) + [x, y, x, y]
    a, c, u, v = projected
    require(0 <= x <= a < u <= x + w <= W and 0 <= y <= c < v <= y + h <= H)
    return (projected / [W, H, W, H]).tolist(), [x, y, x + w, y + h]


def composite(spec, rows, arrays, old, small):
    l, t, r, b = spec["extent"]
    h, w = spec["small"] if small else (b - t, r - l)
    (i, _, _), _, _, (j, sx, sy) = spec["ids"]
    box, place = targets(rows[i]["box"], spec["extent"], (sx, sy), (h, w))
    src, sham, ref, _ = [
        arrays[k][t - dy : b - dy, l - dx : r - dx, :2].astype(np.float32)
        for k, dx, dy in spec["ids"]
    ]

    def generate(image):
        corrected = softened(image - ref, spec["margin"])
        if small:
            corrected = cv2.resize(corrected, (w, h), interpolation=cv2.INTER_AREA)
        return combine(arrays[j], old, corrected, place)

    return box, generate(src), generate(sham)


def history_reader(folder, inputs, arrays, records, pin):
    card = json.loads(checked(records, pin))["items"]
    require(len(inputs) == len(arrays) == len(card))
    lookup = {(row["group"], row["stamp"]): idx for idx, row in enumerate(inputs)}
    require(len(lookup) == len(inputs))

    @lru_cache(maxsize=80)
    def read(i):
        if arrays[i] is not None:
            return np.ascontiguousarray(arrays[i][:, :, 0])
        row = inputs[i]
        raw = checked(folder / (row["digest"] + ".watch.jpg"), row["watch"])
        return geometry(raw, row["size"])[0]

    @lru_cache(maxsize=24)
    def references(i):
        record, row = card[i], inputs[i]
        y = read(i)
        now = cv2.pyrDown(y)
        out = []
        for stamp, mode in zip(record["references"], record["methods"], strict=True):
            require(0 < row["stamp"] - stamp <= 420)
            prior = lookup[(row["group"], stamp)]
            require(inputs[prior]["size"] == row["size"])
            image = read(prior)
            transform = {
                "corners": align_map,
                "stationary": stationary,
                "tiles": anchored,
            }[mode](now, cv2.pyrDown(image))
            require(transform is not None)
            out.append(
                cv2.warpAffine(
                    image, transform, (W, H), borderMode=cv2.BORDER_REFLECT_101
                )
            )
        # A zero-strength paste must reproduce every original input channel exactly.
        restored = combine(
            arrays[i], out, np.zeros((1, 1, 2), np.float32), [0, 0, 1, 1]
        )
        require(checksum(restored.tobytes()) == record["array"])
        return out

    return references
