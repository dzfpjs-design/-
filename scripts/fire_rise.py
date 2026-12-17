"""Cloud-sensitive foreground learning on camera observations, offline only."""
from collections import defaultdict
import math

import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts.fire_onset import require
from scripts.fire_rise_inputs import C, H, W

SIDE, STRIDE = 320, 4


def block(up, width, layers):
    layers = [nn.Conv2d(up, width, 3, 2, 1, bias=False), nn.BatchNorm2d(width), nn.SiLU()] + [
        op for _ in range(layers) for op in
        (nn.Conv2d(width, width, 3, 1, 1, bias=False), nn.BatchNorm2d(width), nn.SiLU())]
    return nn.Sequential(*layers)


class Rise(nn.Module):
    def __init__(self):
        super().__init__()
        self.low = nn.Sequential(block(C, 16, 0), block(16, 32, 1))
        self.mid = block(32, 48, 2)
        self.high = block(48, 72, 2)
        self.deep = block(72, 96, 1)
        self.project_high = nn.Conv2d(96, 72, 1)
        self.quarter = nn.Conv2d(72, 48, 1)
        self.context = nn.Conv2d(48, 32, 1)
        self.out = nn.Sequential(nn.Conv2d(64, 48, 3, padding=1, bias=False),
                                 nn.BatchNorm2d(48), nn.SiLU(),
                                 nn.Conv2d(48, 32, 3, padding=1, bias=False),
                                 nn.BatchNorm2d(32), nn.SiLU(), nn.Conv2d(32, 5, 1))
        with torch.no_grad():
            self.out[-1].bias.copy_(torch.tensor([-4., 0., 0., 0., 0.]))

    def forward(self, image):
        low = self.low(image)
        mid = self.mid(low)
        high = self.high(mid)
        high = high + F.interpolate(self.project_high(self.deep(high)), scale_factor=2)
        mid = mid + F.interpolate(self.quarter(high), scale_factor=2)
        return self.out(torch.cat((low, F.interpolate(self.context(mid), scale_factor=2)), dim=1))


def tensor(batch, device):
    x = torch.from_numpy(batch).to(device).permute(0, 3, 1, 2).float()
    return ((x-128.) / torch.tensor([70., 50., 42., 36., 36., 36., 34., 31.],
                                   device=device)[None, :, None, None]).contiguous()


def objective(output, labels):
    """Supervise a central region, learning the four distances to smoke boundaries."""
    heat = output[:, 0]
    h, w = heat.shape[-2:]
    x = torch.arange(w, device=output.device)[None, None, :] + .5
    y = torch.arange(h, device=output.device)[None, :, None] + .5
    l, t, r, b = (labels[:, :, None, None]/STRIDE).unbind(1)
    cx, cy = (l+r)/2, (t+b)/2
    half_w = ((r-l)*.5).clamp_min(.7)
    half_h = ((b-t)*.5).clamp_min(.7)
    present = (r > l) & (b > t)
    # Cap positive area so large plumes do not outvote small ones.
    d = (((x-cx)/(.4*half_w).clamp(.75, 2.5)).square() +
         ((y-cy)/(.4*half_h).clamp(.75, 2.5)).square())
    peak = present & (d <= 1.0)
    margin = torch.maximum((x-cx).abs()/half_w, (y-cy).abs()/half_h)
    background = torch.where(present, ((margin-.5)*1.4).clamp(0, 1), 1.)
    prob = heat.sigmoid()
    emphasis = peak.float() * torch.exp(-d)
    norm = emphasis.sum((1, 2), keepdim=True).clamp_min(.1)
    weights = emphasis/norm
    instances = present.float().sum().clamp_min(1.)
    pos = F.softplus(-heat)*(1.-prob).square()*weights
    neg = F.softplus(heat)*prob.square()*background*(~peak).float()
    cls = (pos + .33*neg).sum()/instances
    # Predicted rectangles, clipped in log-space for numerical stability.
    left, top, right, bottom = (4*output[:, 1:].clamp(-4., 4.).exp()).unbind(1)
    pl, pt, pr, pb = x-left, y-top, x+right, y+bottom
    iw = (torch.minimum(pr, r) - torch.maximum(pl, l)).clamp_min(0)
    ih = (torch.minimum(pb, b) - torch.maximum(pt, t)).clamp_min(0)
    area = (r-l)*(b-t)+(pr-pl)*(pb-pt)-iw*ih
    iou = iw*ih/area.clamp_min(.01)
    diff = ((pl-l).abs()+(pr-r).abs())/half_w + ((pt-t).abs()+(pb-b).abs())/half_h
    return cls + ((1.8*(1.-iou)+.16*diff)*weights).sum()/instances


def candidates(output, limit=5):
    require(output.ndim == 4 and output.shape[1] == 5, 'Unexpected feature map')
    values = output.detach().cpu()
    heat = values[:, :1]
    h, w = heat.shape[2:]
    peaks = heat == F.max_pool2d(heat, 9, 1, 4)
    indices = heat.masked_fill(~peaks, -torch.inf).flatten(1).topk(limit, dim=1).indices
    rows = values.flatten(2).transpose(1, 2).gather(1, indices[..., None].expand(-1, -1, 5))
    result = []
    for ix, items, eligible in zip(indices.tolist(), rows.tolist(), peaks.flatten(1).gather(1, indices).tolist()):
        found = []
        for j, coords, take in zip(ix, items, eligible):
            if not take:
                continue
            require(all(math.isfinite(v) for v in coords), 'Unusable prediction')
            x, y = j % w + .5, j // w + .5
            l, t, r, b = [4*math.exp(min(4., max(-4., z))) for z in coords[1:]]
            box = [max(0., (x-l)/w), max(0., (y-t)/h), min(1., (x+r)/w), min(1., (y+b)/h)]
            found.append(dict(score=coords[0], box=box))
        result.append(found)
    return result


def crop(img, box, rng, center=None):
    if box:
        l, t, r, b = np.array(box)*[W, H, W, H]
        extent = max(r-l, b-t)
        side = int(min(H, max(extent*1.3, rng.uniform(245, 558))))
        x = rng.integers(max(0, math.ceil(r-side)), min(int(l), W-side)+1)
        y = rng.integers(max(0, math.ceil(b-side)), min(int(t), H-side)+1)
        label = np.array([l-x, t-y, r-x, b-y])*SIDE/side
    else:
        side = int(rng.integers(245, 560))
        if center:
            x = int(np.clip(center[0]-rng.uniform(.2, .8)*side, 0, W-side))
            y = int(np.clip(center[1]-rng.uniform(.2, .8)*side, 0, H-side))
        else:
            x, y = rng.integers(W-side+1), rng.integers(H-side+1)
        label = np.zeros(4)
    patch = cv2.resize(img[y:y+side, x:x+side], (SIDE, SIDE))
    if rng.random() < .5:
        patch = patch[:, ::-1].copy()
        if box:
            label[[0, 2]] = SIDE-label[[2, 0]]
    return patch, label


def transplant(negative, smoke, label, gain):
    """Training-only paired difference augmentation with a feathered support."""
    l, t, r, b = label
    x, y = np.arange(SIDE, dtype=np.float32)+.5, np.arange(SIDE, dtype=np.float32)[:, None]+.5
    distance = np.maximum(np.abs(2*x-l-r)/(r-l), np.abs(2*y-t-b)/(b-t))
    mask = (np.clip((1.13-distance)*3, 0., 1.)*gain).astype(np.float32)
    out = negative.astype(np.float32)
    # Only transfer the observed change, never the mountain or camera time stamp.
    diff = smoke[:, :, 3:].astype(np.float32)-128.
    for i, field in enumerate((diff[:, :, 2]/5, diff[:, :, 4]/4, -diff[:, :, 3]*.7)):
        out[:, :, i] += field*mask
    out[:, :, 3:] += mask[:, :, None]*diff
    return np.uint8(np.clip(out, 0, 255))


class Patches:
    def __init__(self, samples):
        self.early, self.other, self.pre = [], [], []
        self.past = defaultdict(list)
        for row, img in samples:
            if row.get('box'):
                l, t, r, b = row['box']
                if max((r-l)*W, (b-t)*H) > H*.7:
                    continue
                (self.early if row['t'] <= 60 else self.other).append((row, img))
            else:
                self.pre.append(img)
                self.past[row['group']].append(img)
        require(self.other and self.early and self.pre, 'Missing training stratum')

    def batch(self, seed):
        rng = np.random.default_rng(seed)
        images, targets = [], []
        for j in range(10):
            group = self.early if j < 7 else self.other
            row, img = group[rng.integers(len(group))]
            box = row['box']
            x, y = crop(img, box, rng)
            if j < 3:
                background = self.pre[rng.integers(len(self.pre))]
                base, _ = crop(background, None, rng)
                x = transplant(base, x, y, rng.uniform(.65, 1.15))
            same = self.past[row['group']]
            if same and j % 2 == 0:
                # Same location minutes before smoke, including typical glare.
                center = ((box[0]+box[2])*W/2, (box[1]+box[3])*H/2)
                neg, zero = crop(same[rng.integers(len(same))], None, rng, center)
            else:
                neg, zero = crop(self.pre[rng.integers(len(self.pre))], None, rng)
            for a, b in ((x, y), (neg, zero)):
                g = rng.uniform(.62, 1.24)
                images.append(cv2.addWeighted(a, g, a, 0, 128*(1-g)))
                targets.append(b)
        return np.stack(images), np.float32(targets)
