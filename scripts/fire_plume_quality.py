"""Offline plume detector with localization quality and a separate single-image input state."""

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_site_data as site
from scripts import fire_site_fit as base
from scripts.fire_micro_peaks import _peaks
from scripts.fire_pair_model import ANCHOR, STRIDE
from scripts.fire_refine_data import require

HEADS = ("center", "quality")


def current(payload, size):
    y, _, color = site.geometry(payload, size)
    image = np.full(site.SHAPE, 128, dtype=np.uint8)
    import cv2

    image[:, :, :4] = np.stack(
        (y, color, site.delta(y, cv2.blur(y, (11, 11)), 4.0), site.detail(y)), axis=-1
    )
    return image


@torch.no_grad()
def extend(net):
    """Keep pretrained response paths. Add an availability channel and a quality logit."""
    stem = net.stem[0][0]
    first = nn.Conv2d(9, 24, 5, 2, 2, bias=False)
    first.weight.zero_()
    first.weight[:, :8].copy_(stem.weight)
    net.stem[0][0] = first
    before = net.shape[-1]
    end = nn.Conv2d(32, 5, 1)
    end.weight.zero_()
    end.bias.zero_()
    end.weight[:4].copy_(before.weight)
    end.bias[:4].copy_(before.bias)
    net.shape[-1] = end
    return net


def encode(images, registered):
    require(
        len(images) == len(registered) and images.ndim == 4 and images.shape[-1] == 8
    )
    x = base.normalize(images, "history")
    available = registered.reshape(len(x), 1, 1, 1).to(dtype=x.dtype)
    # Missing history is explicit, even for a perfectly stationary scene.
    return torch.cat(
        [x[:, :4], x[:, 4:] * available, (1 - available).expand_as(x[:, :1])], dim=1
    )


def overlap(prediction, bw, bh):
    """Rectangles are in grid units, the label center is at the origin."""
    x, y, w, h = prediction

    def span(delta, size, side):
        lo = torch.minimum(delta - size / 2, -side / 2)
        hi = torch.maximum(delta + size / 2, side / 2)
        return hi - lo, (size + side - (hi - lo)).clamp_min(0)

    cover_x, common_x = span(x, w, bw)
    cover_y, common_y = span(y, h, bh)
    inter = common_x * common_y
    union = (w * h + bw * bh - inter).clamp_min(1e-6)
    cover = (cover_x * cover_y).clamp_min(1e-6)
    iou = (inter / union).clamp(0, 1)
    return iou, iou - (cover - union).clamp_min(0) / cover


def loss(output, truth):
    """Nearby cells regress a shared label. Small labels keep at least one positive cell."""
    n, c, h, w = output.shape
    require(c == 6 and truth.shape == (n, 5))
    valid, cx, cy, bw, bh = [v.reshape(n, 1, 1) for v in truth.unbind(1)]
    bw, bh = (bw * w).clamp_min(0.05), (bh * h).clamp_min(0.05)
    x = torch.arange(w, device=output.device, dtype=output.dtype).view(1, 1, w) + 0.5
    y = torch.arange(h, device=output.device, dtype=output.dtype).view(1, h, 1) + 0.5
    dx, dy = cx * w - x, cy * h - y
    # Equal mass per positive image, including the smallest plumes.
    sx = (bw * 0.22).clamp(0.76, 2.5)
    sy = (bh * 0.22).clamp(0.76, 2.5)
    dist = (dx / sx).square() + (dy / sy).square()
    positive = ((dx.abs() <= sx) & (dy.abs() <= sy)).float() * valid
    soft = torch.exp(-0.5 * dist) * valid
    weight = positive * soft
    weight = weight / weight.sum((1, 2), keepdim=True).clamp_min(1e-5)
    logit, ox, oy, sw, sh, q = output.unbind(1)
    peak = logit.sigmoid()
    negatives = (1 - positive) * (1 - soft).pow(4)
    count = valid.sum().clamp_min(1)
    heat = (
        weight * F.softplus(-logit) * (1 - peak).square()
        + negatives * F.softplus(logit) * peak.square()
    ).sum() / count
    anchor = ANCHOR / STRIDE
    width, height = anchor * sw.clamp(-4, 4).exp(), anchor * sh.clamp(-4, 4).exp()
    iou, giou = overlap((ox - dx, oy - dy, width, height), bw, bh)
    size = (sw - (bw / anchor).log()).abs() + (sh - (bh / anchor).log()).abs()
    offsets = (ox - dx).abs() + (oy - dy).abs()
    regression = (
        weight * (1.5 * (1 - giou) + 0.4 * size + 0.2 * offsets)
    ).sum() / count
    # Do not move a box to make its own predicted quality easier to match.
    quality = (weight * (F.softplus(q) - iou.detach() * q)).sum() / count
    hard = peak.detach().square() * negatives
    hard = hard / hard.sum((1, 2), keepdim=True).clamp_min(1e-5)
    return heat + regression + quality + 0.15 * (hard * F.softplus(q)).sum() / n


def decode(frame, depth=1):
    """Use bounded offsets in the neighboring cells, not just the peak cell."""
    require(
        frame.ndim == 3
        and frame.shape[0] == 6
        and np.isfinite(frame).all()
        and 1 <= depth <= 20
    )
    _, height, width = frame.shape
    heat, dx, dy, sw, sh, q = frame
    base = -np.logaddexp(0.0, -heat)
    result = {}
    for name, scores in zip(HEADS, (base, base - np.logaddexp(0.0, -q)), strict=True):
        ids = [scores.argmax()] if depth == 1 else _peaks(scores)[:depth]
        points = []
        for k in ids:
            y, x = divmod(int(k), width)
            cx = np.clip(x + 0.5 + float(dx[y, x].clip(-3, 3)), 0, width)
            cy = np.clip(y + 0.5 + float(dy[y, x].clip(-3, 3)), 0, height)
            a, b = [
                np.exp(float(v[y, x].clip(-4, 4))) * ANCHOR / (2 * STRIDE)
                for v in (sw, sh)
            ]
            box = np.clip(
                [
                    (cx - a) / width,
                    (cy - b) / height,
                    (cx + a) / width,
                    (cy + b) / height,
                ],
                0,
                1,
            ).tolist()
            points.append(dict(score=float(np.exp(float(scores[y, x]))), box=box))
        result[name] = points
    return result


@torch.inference_mode()
def forecast(net, images, registered, device, depth=1):
    require(len(images) == len(registered))
    net.eval()
    for start in range(0, len(images), 8):
        x = torch.from_numpy(np.stack(images[start : start + 8])).to(device)
        mode = torch.tensor(
            registered[start : start + 8], dtype=torch.bool, device=device
        )
        raw = net(encode(x, mode)).cpu().numpy()
        for frame in raw:
            yield decode(frame, depth)
