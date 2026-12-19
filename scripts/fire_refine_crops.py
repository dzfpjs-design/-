"""Spatially aligned local plume chips. Use the same centers in both camera paths."""

from collections import defaultdict
import json

import cv2
import numpy as np
import torch

from scripts.fire_refine_data import arrays, code, proposals
from scripts.fire_micro_replay import BASE, read
from scripts.fire_site_data import W, H, checked, require
from scripts.fire_site_fit import earliest

SIDE = 64
PREPARED = "31df6d88ddf5801c7fbc76fa12d28237aa12ae8691ce7e9a789f17e1a240fbd8"
NATIVE = {
    "train": "f04af92f8147b1c39a817877636642b06f8e69cea5f9bfd2789517b8b90c7168",
    "valid": "873f44fcffea4a17b51ee9ae630a1a9effa9d9243e7d40753b7035c3eb17b7fd",
    "timeline": "b8117677a6787586fbd1c4190b6135839584762aa23412ba526e23fd5828150f",
    "days": "1baeb0328f7a1a4def4ce5497f6f9df77fa5b36d40ac6560ebe2171454841ced",
}


def pixels(out, split, rows, extra_pin=None):
    if split == "additional":
        folder = out / "raw-extra"
        data = read(folder, "index", extra_pin)
    else:
        folder = out / ("raw-train" if split == "train" else "raw-test")
        index = read(folder / split, "index", NATIVE[split])
        data = []
        for file, pin in sorted(index.items()):
            data.extend(json.loads(checked(folder / split / file, pin))["items"])
    require(len(data) == len(rows))
    for row, entry in zip(rows, data, strict=True):
        require(entry["packet"] == row["packet"])
    return folder, data


def gray(pair, i):
    folder, data = pair
    item = data[i]
    width, height = item["size"]
    raw = checked(folder / (item["packet"] + ".rgb"), item["rgb"])
    require(len(raw) == width * height * 3)
    return cv2.cvtColor(
        np.frombuffer(raw, np.uint8).reshape(height, width, 3), cv2.COLOR_RGB2GRAY
    )


def dataset(split, rows, archive, out, device):
    images = arrays(out, archive, rows, split)
    if split == "train":
        record = read(out, "proposals", PREPARED)
        require(
            record["training"] == BASE
            and record["sources"]
            == code("fire_refine_data", "fire_micro_peaks", "fire_micro_replay")
        )
        guesses = record["rows"]
    else:
        guesses = proposals(archive, device, split)
    for image, g in zip(images, guesses, strict=True):
        require((image is None) == (g is None))
        if g:
            require(1 <= len(g["peaks"]) <= 20 and g["peaks"][0] == g["plain"])
    return images, guesses


def square(box):
    left, top, right, bottom = box
    require(0 <= left < right <= 1 and 0 <= top < bottom <= 1)
    cx, cy = (left + right) * W / 2, (top + bottom) * H / 2
    side = min(384.0, max(44.0, 3.0 * max((right - left) * W, (bottom - top) * H)))
    return cx, cy, side


def local(box, region):
    cx, cy, side = region
    return [
        0.5 + (x * dim - offset) / side
        for x, dim, offset in zip(box, (W, H, W, H), (cx, cy, cx, cy), strict=True)
    ]


def restore(box, region):
    cx, cy, side = region
    return [
        min(1.0, max(0.0, ((float(x) - 0.5) * side + offset) / dim))
        for x, dim, offset in zip(box, (W, H, W, H), (cx, cy, cx, cy), strict=True)
    ]


def cut(image, region):
    cx, cy, side = region
    h, w = image.shape[:2]
    # Pixel centers of identical normalized windows, before and after resampling.
    scale = side / SIDE
    dx = (cx - side / 2 + scale / 2) * w / W - 0.5
    dy = (cy - side / 2 + scale / 2) * h / H - 0.5
    matrix = np.array(
        [[scale * w / W, 0.0, dx], [0.0, scale * h / H, dy]], dtype=np.float64
    )
    return cv2.warpAffine(
        image,
        matrix,
        (SIDE, SIDE),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_REFLECT_101,
    )


def chip(image, raw, region):
    x = cut(image, region)
    y = cut(raw, region)
    fine = cv2.addWeighted(y, 5.0, cv2.GaussianBlur(y, (5, 5), 1.0), -5.0, 128.0)
    return np.dstack([x, y, fine])


def visible(box):
    x, y, r, b = box
    return (
        min(x, y, 1 - r, 1 - b) >= 0.015 and max(abs(x + r - 1), abs(y + b - 1)) <= 0.53
    )


def pools(rows, guesses):
    require(len(rows) == len(guesses) and all(r["split"] == "train" for r in rows))
    zero = earliest(rows)
    bags = [defaultdict(list) for _ in range(3)]
    for i, (row, guess) in enumerate(zip(rows, guesses, strict=True)):
        if not guess:
            continue
        event = row["event"]
        delay = row["stamp"] - zero[event]
        if not row["box"]:
            if delay <= -300:
                bags[2][event].append((i, [square(p["box"]) for p in guess["peaks"]]))
            continue
        require(delay >= 0)
        options = [square(p["box"]) for p in guess["peaks"]]
        options = [region for region in options if visible(local(row["box"], region))]
        bags[int(delay >= 60)][event].append((i, options))
    require(all(bags))
    return [list(b.values()) for b in bags]


def draw(pool, rng):
    return pool[int(rng.integers(len(pool)))]


def training_crop(options, target, rng):
    if not target:
        return (options[0] if rng.random() < 0.5 else draw(options, rng)), [0.0] * 4
    if options and rng.random() < 0.5:
        region = draw(options, rng)
    else:
        x, y, side = square(target)
        size = max(
            32.0,
            side * rng.uniform(0.63, 1.59),
            1.5 * W * (target[2] - target[0]),
            1.5 * H * (target[3] - target[1]),
        )
        dx, dy = rng.uniform(-0.145, 0.145, 2) * size
        region = (x + dx, y + dy, size)
    box = local(target, region)
    require(visible(box))
    return region, box


def batch(rows, images, raw, bags, rng):
    chips = []
    truth = []
    for k in range(64):
        # Sample events first. Negative patches come from real detector peaks.
        pool = 0 if k < 8 else (1 if k < 32 else 2)
        i, options = draw(draw(bags[pool], rng), rng)
        region, box = training_crop(options, rows[i]["box"], rng)
        patch = chip(images[i], raw[i], region)
        if rng.random() < 0.5:
            patch = patch[:, ::-1, :]
            if pool != 2:
                box = [1 - box[2], box[1], 1 - box[0], box[3]]
        chips.append(patch)
        truth.append([float(pool != 2), *box])
    return torch.from_numpy(np.stack(chips)), torch.tensor(truth, dtype=torch.float32)
