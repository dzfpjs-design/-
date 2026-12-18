"""Development only. Test small smoke signatures on unrelated historical backgrounds."""
import argparse
import os
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_outline_train as old
from scripts.fire_onset import require

HOME = '微烟迁移-1218'
ARMS = ('scales', 'transfer')
MIN_WIDTH = 12
MAX_WIDTH = 86


def margin(shape, box, polygon):
    """Return a soft support and an outside band for local exposure correction."""
    h, w = shape
    edge = np.array([w, h], dtype=np.float32)
    lo, hi = np.asarray(box)*edge
    radius = max(1.25, .075*float(max(hi-lo)))
    require(np.isfinite(radius) and np.all(hi > lo), 'Invalid training box')
    if polygon is not None:
        points = polygon*edge
    else:
        points = np.array([lo, [hi[0], lo[1]], hi, [lo[0], hi[1]]])
    core = np.zeros(shape, np.uint8)
    cv2.fillPoly(core, [np.rint(points-.5).astype(np.int32)], 1)
    outside = cv2.distanceTransform(1-core, cv2.DIST_L2, 3)
    weight = cv2.GaussianBlur(core.astype(np.float32), (0, 0), radius)
    return weight, (outside > 3*radius) & (outside < 7*radius)


def signature(frames, box, polygon):
    """Only the current-minus-history change. No donor RGB or historical background."""
    gray = frames[:, :, 0].astype(np.float32)
    prior = frames[:, :, 2:4].mean(2, dtype=np.float32)
    support, ring = margin(gray.shape, box, polygon)
    if ring.sum() < 64:
        return None
    delta = gray - prior
    delta -= np.median(delta[ring])
    blurred = cv2.GaussianBlur(delta, (5, 5), 1.0)
    # Avoid transferring highly textured registration edges and camera noise.
    excess = np.clip(blurred, -64., 64.)*support
    if not np.any(support > .50) or np.percentile(np.abs(excess[support > .50]), 90) < 5:
        return None
    return excess


def transplant(background, excess, ratio, strength):
    """Keep recipient chronology and scale the donor about the crop centre."""
    h, w, channels = background.shape
    require(excess.shape == (h, w) and channels == 6 and .25 <= ratio <= 1.
            and 0 < strength <= 1.25 and np.isfinite(excess).all(), 'Invalid transfer')
    m = cv2.getRotationMatrix2D(((w-1)*.5, (h-1)*.5), 0, ratio)
    d = cv2.warpAffine(excess, m, (w, h), flags=cv2.INTER_LINEAR)*strength
    output = background.copy()
    for c in (0, 4, 5):
        output[:, :, c] = np.rint(background[:, :, c]+d).clip(0, 255).astype(np.uint8)
    return output


def resize(points, ratio):
    if points is None:
        return None
    return (points-.5)*ratio + .5


class Draw:
    """Identical draws, geometry, exposure and labels for both training arms."""
    def __init__(self, root):
        source = old.Draw(root)
        self.pools = {}
        for k, pool in source.pools.items():
            self.pools[k] = []
            for pixels, box, core in pool:
                signal = None
                if k.startswith('early'):
                    require(np.allclose(box.mean(0), .5, atol=1e-5), 'Off-centre donor')
                    width = max(box[1]-box[0])*pixels.shape[0]
                    if MIN_WIDTH <= width <= MAX_WIDTH:
                        signal = signature(pixels, box, core)
                self.pools[k].append((pixels, box, core, signal))
        self.counts = source.counts | {'eligible': sum(s is not None for pool in self.pools.values()
                                                      for *_, s in pool)}
        require(self.counts['eligible'] > 0, 'Missing early smoke signatures')

    def batch(self, seed, method):
        require(method in ARMS, 'Unknown training method')
        rng = np.random.default_rng(seed)
        x, y, z = [], [], []
        for name, count in old.DRAW.items():
            pool = self.pools[name]
            for i in rng.integers(0, len(pool), count):
                pixels, box, core, delta = pool[i]
                flip, scale = rng.random() < .5, rng.uniform(.86, 1.38)
                shift, gain = rng.uniform(-.14, .14, 2), rng.uniform(.75, 1.25)
                if delta is not None and rng.random() < .62:
                    recipient = self.pools['hard' if rng.random() < .4 else 'background']
                    scene = recipient[rng.integers(len(recipient))][0]
                    ratio = max(MIN_WIDTH/(pixels.shape[0]*max(box[1]-box[0])), rng.uniform(.42, .92))
                    strength = rng.uniform(.72, 1.15)
                    if method == 'transfer':
                        pixels = transplant(scene, delta, ratio, strength)
                    else:
                        # Never reflect the centre smoke into a second, unlabelled plume.
                        h, w = pixels.shape[:2]
                        m = cv2.getRotationMatrix2D(((w-1)*.5, (h-1)*.5), 0, ratio)
                        pixels = cv2.warpAffine(pixels, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
                    box, core = resize(box, ratio), resize(core, ratio)
                x.append(old.net.features(pixels, flip, scale, shift, gain))
                edges, mask = old.net.transform(box, core, True, flip, scale, shift)
                y.append(edges)
                z.append(mask)
        return tuple(np.stack(t) for t in (x, y, z))


def protocol(root, device):
    return dict(parent=old.protocol(root, device), arms=list(ARMS), code=old.sha(Path(__file__)),
                parent_code=old.sha(Path(old.__file__)))


def train(root, device):
    old.clips.init()
    torch.set_num_threads(2)
    work = root/HOME/'models'
    plan = old.seal(work/'plan.json', protocol(root, device))
    sample = Draw(root)
    checks = old.validation(root)
    print(sample.counts, len(checks[1]), flush=True)
    winners = {m: old.arm(work/m, plan, m, sample, checks, device) for m in ARMS}
    print('selected', old.seal(work/'selected.json', dict(plan=plan, counts=sample.counts, winners=winners)),
          flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--device', choices=('cpu', 'mps', 'cuda'), default='cpu')
    args = cli.parse_args()
    train(args.root.resolve(), args.device)
