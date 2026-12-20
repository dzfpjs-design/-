"""Single-exposure proposal refinement. No input contains camera identity, dates or absolute positions."""

from collections import Counter
import math

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from scripts import fire_patch_inputs as data
from scripts.fire_blind_infer import check

MODES = ("scores", "visual", "contrast")
SEED = 412973
EPOCHS = 18
STEPS = 25
WIDTH = 256*8*8
CHANNELS = WIDTH + 512*4*4


class Refiner(nn.Module):
    def __init__(self, mode):
        super().__init__()
        check(mode in MODES)
        self.visual = mode != "scores"
        if self.visual:
            layer = data.region.fit.head.block
            self.local = layer(256, 32, 1)
            self.scene = layer(512, 32, 1)
            self.patch = nn.Sequential(layer(64, 48, 3), nn.MaxPool2d(2), layer(48, 16, 3),
                                       nn.Dropout2d(.1), nn.Flatten(), nn.Linear(256, 48),
                                       nn.LayerNorm(48), nn.SiLU())
        self.scores = nn.Sequential(nn.Linear(7, 24), nn.SiLU(), nn.Linear(24, 24), nn.SiLU())
        self.out = nn.Sequential(nn.Linear(72 if self.visual else 24, 48), nn.SiLU(), nn.Linear(48, 5))
        with torch.no_grad():
            self.out[-1].weight[1:].mul_(.05)
            self.out[-1].bias.zero_()

    def forward(self, maps, aux):
        code = self.scores(aux)
        if self.visual:
            a = maps[:, :WIDTH].reshape(-1, 256, 8, 8)
            b = maps[:, WIDTH:].reshape(-1, 512, 4, 4)
            x = self.local(F.normalize(a, dim=1)*16)
            y = self.scene(F.normalize(b, dim=1)*math.sqrt(512))
            y = F.interpolate(y, scale_factor=2, mode="bilinear", align_corners=False)
            appearance = self.patch(torch.cat((x, y), dim=1))
            code = torch.cat((code, appearance), dim=1)
        return self.out(code)


def correct(anchors, offsets):
    """Regress from the actual box size, including plumes smaller than one backbone grid cell."""
    extent = anchors[:, 2:] - anchors[:, :2]
    centre = anchors[:, :2] + (.5 + .95 * offsets[:, :2].tanh()) * extent
    radius = .5 * extent * torch.exp(1.2 * offsets[:, 2:].tanh())
    low = (centre-radius).clamp(0., 1.)
    high = (centre+radius).clamp(0., 1.)
    boxes = torch.cat((low, high), dim=1)
    return torch.where(((high-low).amin(dim=1) > 0)[:, None], boxes, anchors)


def overlap(pred, truth):
    def area(t):
        return (t[:, 2:] - t[:, :2]).prod(1)

    low = torch.maximum(pred[:, :2], truth[:, :2])
    high = torch.minimum(pred[:, 2:], truth[:, 2:])
    intersection = (high-low).clamp(min=0).prod(1)
    union = area(pred) + area(truth) - intersection
    span = (torch.maximum(pred[:, 2:], truth[:, 2:]) -
            torch.minimum(pred[:, :2], truth[:, :2])).prod(1)
    iou = intersection / union.clamp(min=1e-10)
    return iou - (span-union) / span.clamp(min=1e-10)


def tensor_rows(items, device):
    return [torch.tensor([r[k] for r in items], dtype=torch.float32, device=device) for k in ("box", "aux")]


def take(maps, aux, indices, device, flip=False):
    ids = torch.as_tensor(indices, dtype=torch.long, device=device)
    x = maps.index_select(0, ids).float()
    if flip:
        a = x[:, :WIDTH].reshape(-1, 256, 8, 8).flip(3)
        b = x[:, WIDTH:].reshape(-1, 512, 4, 4).flip(3)
        x = torch.cat((a.flatten(1), b.flatten(1)), dim=1)
    return x, aux.index_select(0, ids), ids


def distribution(indices, items, labels, weights):
    check(indices and len(indices) == len(weights))
    identities = [(labels[items[i]["key"]]["site"], labels[items[i]["key"]]["event"])
                  for i in indices]
    counts = Counter(identities)
    values = np.asarray([w/math.sqrt(counts[g]) for w, g in zip(weights, identities, strict=True)])
    return np.asarray(indices), values / values.sum()


class Training:
    def __init__(self, rows, items, maps, device):
        labels = {r["digest"]: r for r in rows}
        lookup = {(r["key"], r["index"]): i for i, r in enumerate(items)}
        pos, neg, good, bad, pairs, truth = [], [], [], [], [], []
        for i, r in enumerate(items):
            row = labels[r["key"]]
            target = row["box"]
            truth.append(target or [0., 0., 0., 0.])
            if r["control"]:
                src = lookup[tuple(r["source"])]
                check(not target and not items[src]["control"] and items[src]["box"] == r["box"] and
                      items[src]["aux"] == r["aux"] and labels[items[src]["key"]]["group"] == row["group"])
                pairs.append((src, i))
                continue
            quality = data.pair.iou(r["box"], target) if target else 0.
            if quality >= .20:
                pos.append(i)
                good.append((2 if data.pair.area(target) <= .001 else 1)*(1 + quality))
            elif quality <= .05:
                neg.append(i)
                bad.append((1 + 4*math.exp(7*r["aux"][0])) * (2 if row["supplement"] else 1))
        self.positive = distribution(pos, items, labels, good)
        self.negative = distribution(neg, items, labels, bad)
        self.pairs = np.array(pairs)
        check(len(pairs) > 0)
        self.truth = torch.tensor(truth, device=device, dtype=torch.float32)
        self.box, self.aux = tensor_rows(items, device)
        self.maps = maps
        self.device = device
        self.counts = dict(positive=len(pos), negative=len(neg), paired=len(pairs))

    def sample(self, rng, contrast):
        p, q = self.positive
        n, r = self.negative
        base = np.concatenate((rng.choice(p, 80, p=q), rng.choice(n, 160, p=r)))
        # Same draws and flip sequence for every arm. Pair negatives have no score shortcut.
        matched = self.pairs[rng.integers(len(self.pairs), size=32)].T.reshape(-1)
        return (np.concatenate((base, matched)) if contrast else base), bool(rng.integers(2))

    def loss(self, model, rng, contrast):
        indices, flip = self.sample(rng, contrast)
        x, aux, ids = take(self.maps, self.aux, indices, self.device, flip)
        output = model(x, aux)
        pos = ids[:80]
        shift = output[:80, 1:]
        if flip:
            shift = torch.cat((-shift[:, :1], shift[:, 1:]), dim=1)
        corrected = correct(self.box.index_select(0, pos), shift)
        agreement = overlap(corrected, self.truth.index_select(0, pos))
        target = (.5 + .5 * agreement.detach().clamp(0., 1.))
        logits = output[:, 0]
        cls = F.binary_cross_entropy_with_logits(logits[:80], target)
        background = F.softplus(logits[80:240]).mean()
        loss = cls + background + 1.5 * (1 - agreement).mean()
        if contrast:
            earlier = logits[272:]
            match = logits[240:272]
            loss = loss + .3 * F.softplus(.8 + earlier - match).mean()
        return loss


@torch.inference_mode()
def infer(model, items, maps, device):
    model.eval()
    anchors, aux = tensor_rows(items, device)
    raw = []
    for i in range(0, len(items), 256):
        last = min(len(items), i+256)
        raw.append(model(maps[i:last].float(), aux[i:last]))
    output = torch.cat(raw)
    boxes = correct(anchors, output[:, 1:])
    packed = torch.cat((output[:, :1], boxes), dim=1).cpu().tolist()
    best = {}
    for row, (score, *box) in zip(items, packed, strict=True):
        key = row["key"]
        check(not row["control"] and math.isfinite(score))
        data.pair.valid([[1, box]])
        if key not in best or best[key]["score"] < score:
            best[key] = dict(score=score, box=box, before=row["box"])
    return best


def calibrate(rows, best):
    """Fit two thresholds at the frame level including frames with no usable proposals."""
    check(best.keys() <= {r["digest"] for r in rows})
    background = [r for r in rows if not r["box"]]
    marked = [r for r in rows if r["box"]]
    scores = sorted((best[r["digest"]]["score"] for r in background if r["digest"] in best), reverse=True)
    cap = len(background)//50
    check(len(scores) > cap and marked and all(math.isfinite(v) for v in scores))
    levels = {"strict": scores[0], "review": scores[cap]}
    # IoU on calibration only, with no tuning against the development replay.
    values = {}
    for name, threshold in levels.items():
        seen = [r for r in marked if r["digest"] in best and best[r["digest"]]["score"] > threshold]
        hits = [data.pair.iou(r["box"], best[r["digest"]]["box"]) for r in seen]
        values[name] = dict(limit=threshold, negative=sum(p > threshold for p in scores),
                            prompt=len(hits), accurate=sum(v >= .5 for v in hits),
                            utility=sum(v + .5*(v >= .5) - .25*(v < .1) for v in hits))
    return dict(cuts=values, value=values["strict"]["utility"] + values["review"]["utility"])
