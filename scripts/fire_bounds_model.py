"""Causal refinement on existing 112px patches using categorical left/top/right/bottom edges."""

import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

N = 28


def conv(cin, cout, stride=1):
    return nn.Sequential(nn.Conv2d(cin, cout, 3, stride, 1, bias=False), nn.BatchNorm2d(cout), nn.SiLU())


class Bounds(nn.Module):
    def __init__(self):
        super().__init__()
        self.local = nn.Sequential(conv(12, 16, 2), conv(16, 24, 2), conv(24, 24))
        self.context = nn.Sequential(conv(24, 32, 2), conv(32, 48), conv(48, 48))
        self.maps = nn.Sequential(conv(72, 32), conv(32, 24), nn.Conv2d(24, 5, 1))
        self.flag = nn.Sequential(nn.Linear(144, 48), nn.SiLU(), nn.Dropout(0.15), nn.Linear(48, 1))

    def forward(self, x):
        fine = self.local(x)
        ctx = self.context(fine)
        spread = F.interpolate(ctx, scale_factor=2, mode="bilinear", align_corners=False)
        layers = self.maps(torch.cat([fine, spread], 1))
        # Pool perpendicular to each edge, keeping the full 28 bin spatial axis.
        sides = torch.stack([layers[:, i].amax(dim=1 + (i % 2)) for i in range(4)], 1)
        summary = torch.cat([ctx.mean((2, 3)), ctx.amax((2, 3)), ctx[:, :, 4:10, 4:10].mean((2, 3))], 1)
        return self.flag(summary).squeeze(1), sides, layers[:, 4]


def decode(sides):
    axis = (torch.arange(N, device=sides.device, dtype=torch.float32) + 0.5) / N
    return (sides.softmax(-1) * axis).sum(-1)


def losses(pred, truth):
    flag, sides, mask = pred
    pos = (truth[:, 2] > truth[:, 0]).float()
    bce = F.binary_cross_entropy_with_logits(flag, pos, reduction="none")
    presence = (bce * (1 - (-bce).exp())).mean()
    axis = torch.arange(N, device=truth.device, dtype=torch.float32)
    center = (truth * N - 0.5).clamp(0, N - 1)
    soft = (1 - (axis - center.unsqueeze(-1)).abs()).clamp_min(0)
    dfl = -(soft * sides.log_softmax(-1)).sum(-1).mean(-1)
    box = decode(sides)
    left, right = box.chunk(2, dim=1)
    a, b = truth.chunk(2, dim=1)
    overlap = (torch.minimum(b, right) - torch.maximum(a, left)).clamp_min(0).prod(1)
    total = ((b - a).prod(1) + (right - left).clamp_min(0).prod(1) - overlap).clamp_min(1e-6)
    geometry = 1 - overlap / total + 4 * (box - truth).abs().mean(1)
    # Weak rectangular supervision. It is not a human pixel segmentation.
    xy = (axis + 0.5) / N
    inside = ((xy > a.unsqueeze(-1)) & (xy < b.unsqueeze(-1))).float()
    target = inside[:, 1, :, None] * inside[:, 0, None, :]
    raw = F.binary_cross_entropy_with_logits(mask, target, reduction="none")
    pixel = (raw * (1 + 10 * target)).mean((1, 2))
    main = (pos * (dfl + 0.8 * geometry)).sum() / pos.sum().clamp_min(1)
    return 2 * presence + main + 0.7 * pixel.mean()


def batch(x, device):
    # MPS batchnorm backward needs a contiguous input, especially at the skip connection.
    tensor = torch.from_numpy(x).to(device, dtype=torch.float32).permute(0, 3, 1, 2).contiguous()
    return (tensor - 128.0) / 42.0


def transform(images, labels, rng):
    out = np.empty_like(images)
    targets = labels.copy()
    for i, (x, y) in enumerate(zip(images, targets)):
        flip = rng.random() < 0.5
        scale = rng.uniform(0.8, 1.25)
        delta = rng.uniform(-0.055, 0.055, 2)
        sign = -1 if flip else 1
        matrix = np.float32(
            [
                [scale * sign, 0, 55.5 * (1 - scale * sign) + 112 * delta[0]],
                [0, scale, 55.5 * (1 - scale) + 112 * delta[1]],
            ]
        )
        if y[2] > y[0]:
            z = (y.reshape(2, 2) - 0.5) * scale
            z[:, 0] *= sign
            y[:] = (np.sort(z, axis=0) + 0.5 + delta).clip(0, 1).ravel()
        # OpenCV's 12-channel warp is not supported by every build.
        for j in (0, 4, 8):
            out[i, :, :, j : j + 4] = cv2.warpAffine(
                x[:, :, j : j + 4],
                matrix,
                (112, 112),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REFLECT_101,
            )
    return out, targets
