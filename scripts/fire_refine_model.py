"""Second-stage plume localization on real aligned observations, independent of annotations."""

import math

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

from scripts.fire_pair_model import Block, conv
from scripts.fire_refine_crops import SIDE, chip, restore, square
from scripts.fire_site_fit import normalize, require


def coordinates(x):
    return (torch.arange(x.shape[-1], device=x.device, dtype=x.dtype) + 0.5) / x.shape[
        -1
    ]


class LocalPlume(nn.Module):
    def __init__(self):
        super().__init__()
        self.low = nn.Sequential(conv(10, 24, 2, 5), conv(24, 32, 2), Block(32))
        self.high = nn.Sequential(conv(32, 48, 2), Block(48), Block(48))
        self.head = nn.Sequential(conv(80, 40), Block(40), nn.Conv2d(40, 4, 1))

    def forward(self, images):
        views = normalize(images[:, :, :, :8], "history")
        detail = images[:, :, :, 8:].float().permute(0, 3, 1, 2)
        extra = torch.cat(
            [(detail[:, :1] - 120.0) / 60.0, (detail[:, 1:] - 128.0) / 32.0], 1
        ).clamp(-4, 4)
        a = self.low(torch.cat([views, extra], dim=1))
        b = F.interpolate(self.high(a), scale_factor=2, mode="nearest")
        out = self.head(torch.cat((a, b), dim=1))
        heat = out[:, 0]
        prob = heat.flatten(1).softmax(1).view_as(heat)
        grid = coordinates(heat)
        center = torch.stack(
            [(prob.sum(dim=1) * grid).sum(1), (prob.sum(dim=2) * grid).sum(1)], dim=1
        )
        log_size = (prob[:, None] * out[:, 1:3]).sum((2, 3))
        half = log_size.clamp(-3.0, 1.35).exp() / 8.0
        quality = (prob * out[:, 3]).sum((1, 2))
        return quality, torch.cat((center - half, center + half), 1), heat, log_size


def objective(prediction, target):
    logits, boxes, heat, log_size = prediction
    present = target[:, 0]
    a, b = boxes[:, :2], boxes[:, 2:]
    left, right = target[:, 1:3], target[:, 3:]
    size = (right - left).clamp_min(1.0e-4)
    center = (left + right) * 0.5
    intersect = (torch.minimum(b, right) - torch.maximum(a, left)).clamp_min(0).prod(1)
    union = (b - a).prod(1) + size.prod(1) - intersect
    bound = (torch.maximum(b, right) - torch.minimum(a, left)).prod(1).clamp_min(1.0e-6)
    giou = intersect / union.clamp_min(1.0e-6) - (bound - union) / bound
    scale = (log_size - (size * 4.0).log()).abs().sum(1)
    shift = (((a + b) * 0.5 - center).abs() / size.clamp_min(0.08)).sum(1)
    grid = coordinates(heat)
    d = ((grid - center[:, 0:1]) / size[:, 0:1].mul(0.17).clamp(0.04, 0.095)).square()[
        :, None, :
    ] + ((grid - center[:, 1:2]) / size[:, 1:2].mul(0.17).clamp(0.04, 0.095)).square()[
        :, :, None
    ]
    truth = (-0.5 * d).flatten(1).softmax(1)
    spatial = -(truth * heat.flatten(1).log_softmax(1)).sum(1)
    loss = 2.0 * (1.0 - giou) + 0.6 * scale + 0.45 * shift + 0.45 * spatial
    return F.binary_cross_entropy_with_logits(logits, present) + (
        loss * present
    ).sum() / present.sum().clamp_min(1.0)


def windows(images, raw, guesses):
    chips = []
    places = []
    for i, (img, gray, g) in enumerate(zip(images, raw, guesses, strict=True)):
        if g is None:
            require(img is None)
            continue
        for p in g["peaks"]:
            region = square(p["box"])
            chips.append(chip(img, gray, region))
            places.append((i, region, p))
    if not chips:
        return None, places
    return torch.from_numpy(np.stack(chips)), places


def merge(peak, quality, box, region):
    original = peak["box"]
    fixed = restore(box, region)
    valid = fixed[2] > fixed[0] and fixed[3] > fixed[1]
    # Detector scores are probabilities, local scores are logits.
    p = min(1.0 - 1.0e-8, max(1.0e-8, peak["score"]))
    combined = math.log(p) - math.log1p(-p) + 0.7 * quality
    return dict(
        box=fixed if valid else original,
        original=original,
        source=peak["score"],
        score=1.0 / (1.0 + math.exp(-min(60.0, max(-60.0, combined)))),
        valid=valid,
    )


@torch.inference_mode()
def predict(net, cache, count, device):
    net.eval()
    crops, places = cache
    result = [[] for _ in range(count)]
    if crops is None:
        require(not places)
        return result
    require(tuple(crops.shape) == (len(places), SIDE, SIDE, 10))
    for start in range(0, len(places), 256):
        entries = places[start : start + 256]
        logits, boxes, *_ = net(crops[start : start + 256].to(device))
        values = torch.cat([logits[:, None], boxes], 1).cpu().numpy()
        require(np.isfinite(values).all())
        for (i, region, peak), v in zip(entries, values, strict=True):
            result[i].append(merge(peak, float(v[0]), v[1:], region))
    return result


def choices(candidates, threshold, calibrated):
    """Disentangle box geometry, order and which frames receive a suggestion."""
    if not candidates:
        return dict.fromkeys(("original", "fixed", "order", "joint"))
    first = candidates[0]
    best = max(candidates, key=lambda pick: pick["score"])
    active = first["source"] > threshold + 1.0e-5
    return dict(
        original=first["original"] if active else None,
        fixed=first["box"] if active else None,
        order=best["box"] if active else None,
        joint=best["box"] if best["score"] > calibrated + 1.0e-5 else None,
    )
