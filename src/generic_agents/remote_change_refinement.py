"""Review-only bitemporal RGB segmentation. No external code or device control."""
from collections.abc import Mapping

import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from .remote_change_candidate import Review, _support


class _Block(nn.Sequential):
    def __init__(self, incoming, channels):
        super().__init__(
            nn.Conv2d(incoming, channels, 3, padding=1, bias=False),
            nn.BatchNorm2d(channels), nn.SiLU(),
            nn.Conv2d(channels, channels, 3, padding=1, bias=False),
            nn.BatchNorm2d(channels), nn.SiLU(),
        )


class SpatialChangeNet(nn.Module):
    """A compact encoder-decoder for paired forest RGB capture."""
    def __init__(self):
        super().__init__()
        self.first = _Block(16, 16)
        self.middle = _Block(16, 32)
        self.coarse = _Block(32, 48)
        self.context = _Block(48, 64)
        self.merge2 = _Block(112, 48)
        self.merge1 = _Block(80, 32)
        self.merge0 = _Block(48, 16)
        self.out = nn.Conv2d(16, 1, 1)

    @staticmethod
    def _encode(rgb):
        r, g, b = rgb.chunk(3, dim=1)
        return torch.cat(((rgb-0.35)*4, (g-r)*10, (g-b)*10), dim=1)

    @staticmethod
    def _join(coarse, detail):
        up = F.interpolate(coarse, size=detail.shape[-2:], mode='bilinear', align_corners=False)
        return torch.cat((up, detail), dim=1)

    def forward(self, pair):
        a, b = pair.chunk(2, dim=1)
        x = torch.cat((self._encode(a), self._encode(b), (b-a)*6, (b-a).abs()*6), dim=1)
        h0 = self.first(x)
        h1 = self.middle(F.max_pool2d(h0, 2))
        h2 = self.coarse(F.max_pool2d(h1, 2))
        h3 = self.context(F.max_pool2d(h2, 2))
        d2 = self.merge2(self._join(h3, h2))
        d1 = self.merge1(self._join(d2, h1))
        d0 = self.merge0(self._join(d1, h0))
        return self.out(d0)


class SpatialReviewer:
    """Score 480 px co-registered forest pairs using reviewed numeric weights.

    Offline evaluation only. No device selection, network access, checkpoint
    execution, or implicit re-scaling of sensor data. The caller must verify
    registration, cloud masking, provenance and acquisition domain upstream.
    """

    def __init__(self, params: Mapping[str, np.ndarray], *, threshold: float, min_region: int):
        if (type(threshold) not in (float, int) or not 0 < threshold < 1
                or type(min_region) is not int or not 1 <= min_region <= 480**2):
            raise ValueError("invalid calibration")
        # Avoid changing the caller's random stream when creating an empty model.
        with torch.random.fork_rng(devices=[]):
            net = SpatialChangeNet()
        expected = net.state_dict()
        if not isinstance(params, Mapping) or set(params) != set(expected):
            raise ValueError("unexpected weights")
        state = {}
        for key, tensor in expected.items():
            item = params[key]
            if (not isinstance(item, np.ndarray) or item.shape != tuple(tensor.shape)
                    or item.dtype != tensor.numpy().dtype or not np.isfinite(item).all()
                    or item.min() < -1e4 or item.max() > 1e6
                    or (key.endswith(("running_var", "num_batches_tracked")) and item.min() < 0)):
                raise ValueError(f"invalid coefficient {key}")
            state[key] = torch.from_numpy(item.copy())
        net.load_state_dict(state)
        self._net = net.eval()
        self._threshold = threshold
        self._min_region = min_region

    @torch.inference_mode()
    def review(self, before: np.ndarray, after: np.ndarray, valid: np.ndarray, *, domain: str) -> Review:
        """Inputs are RGB bytes in chronological order. Scores are not probabilities."""
        if not isinstance(domain, str) or domain != "forest":
            raise ValueError("expected the forest acquisition domain")
        if (not all(isinstance(img, np.ndarray) and img.dtype == np.uint8
                    and img.shape == (480, 480, 3) for img in (before, after))
                or not isinstance(valid, np.ndarray) or valid.dtype != np.bool_
                or valid.shape != (480, 480) or not valid.any()):
            raise ValueError("expected aligned RGB bytes and a non-empty common validity mask")

        inputs = np.concatenate((before, after), axis=-1)
        inputs[~valid] = 0
        identical = np.array_equal(inputs[..., :3], inputs[..., 3:])
        x = torch.from_numpy(inputs).permute(2, 0, 1).unsqueeze(0).contiguous().float() / 255
        logits = self._net(x)[0, 0]
        if not torch.isfinite(logits).all().item():
            raise ValueError("non-finite model output")
        score = logits.sigmoid().numpy()
        score[~valid] = np.nan
        score[valid & ~_support(before, after, valid)] = 0
        raw = (score >= self._threshold).astype(np.uint8)
        _, labels, stats, _ = cv2.connectedComponentsWithStats(raw, connectivity=8)
        keep = stats[:, cv2.CC_STAT_AREA] >= self._min_region
        keep[0] = False
        return Review(score, keep[labels], identical)
