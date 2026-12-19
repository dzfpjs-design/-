"""Research model for sparse distant plume localization, no service registration."""
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts.fire_bench import checksum
from scripts.fire_feature_maps import checked
from scripts.fire_prior_cues import require
from scripts.fire_ridge_views import SIDE, TRAIN_AUG, intersection


def load_views(dest, name, pin, count):
    directory = dest/'views'/name
    meta = json.loads(checked(directory/'index.json',pin))
    policy = json.loads(checked(dest/'views/config.json',meta['policy']))
    require(policy['side']==SIDE and policy['train_aug']==TRAIN_AUG and
            policy['script']==checksum(Path(__file__).with_name('fire_ridge_views.py').read_bytes()))
    records = [None]*count
    for block,sha in sorted(meta['blocks'].items()):
        require(Path(block).name==block)
        card = json.loads(checked(directory/block,sha))
        require(card['policy']==meta['policy'] and len(card['ids'])==len(card['offset'])-1)
        raw = checked(directory/Path(block).with_suffix('.npz'),card['data'])
        with np.load(BytesIO(raw),allow_pickle=False) as batch:
            features, crops = batch['geometry'],batch['views']
        n = len(features)
        require(features.shape==(n,10) and crops.shape==(n,SIDE,SIDE,9) and crops.dtype==np.uint8)
        require(np.isfinite(features).all() and features.min(initial=0)>=0 and features.max(initial=0)<=1)
        bounds = card['offset']
        require(bounds[0]==0 and bounds[-1]==n and bounds==sorted(bounds))
        for i,lo,hi,ok in zip(card['ids'],bounds[:-1],bounds[1:],card['stable'],strict=True):
            require(0<=i<count and records[i] is None)
            records[i] = (features[lo:hi],crops[lo:hi],ok)
    require(all(r is not None for r in records))
    return records


def normalize(pixels, temporal):
    """Same spatial scale in each view. Preserve the light and texture above and below a ridge."""
    rgb = pixels.float().permute(0,3,1,2)
    now,near,old = rgb.chunk(3,1)
    def edges(im):
        gray = im.mean(1,keepdim=True)
        return (gray-F.avg_pool2d(gray,5,stride=1,padding=2,count_include_pad=False)).abs()
    texture = edges(now)
    channels = [(now-127)/58, texture/9]
    if temporal:
        for frame in (near,old):
            fade = now-frame
            # Compensate global exposure using the patch perimeter only.
            light = (fade[:,:,:3].mean((2,3),keepdim=True)+fade[:,:,-3:].mean((2,3),keepdim=True))*.5
            channels.extend([(fade-light)/16,(texture-edges(frame))/6])
    return torch.cat(channels,1).clamp(-4,4)


class PatchNet(nn.Module):
    def __init__(self, temporal):
        super().__init__()
        self.temporal = temporal
        def conv(i,o,stride=1):
            return nn.Sequential(nn.Conv2d(i,o,3,stride,1,bias=False), nn.BatchNorm2d(o),nn.SiLU())
        # Keep the three vertical bands separate through classification.
        self.body = nn.Sequential(conv(12 if temporal else 4,20,2),conv(20,24),conv(24,36,2),
                                  conv(36,40),conv(40,48),nn.AvgPool2d(3))
        self.head = nn.Sequential(nn.Flatten(),nn.Linear(48*9,64),nn.SiLU(),nn.Dropout(.15),nn.Linear(64,5))

    def forward(self,pixels):
        return self.head(self.body(normalize(pixels,self.temporal)))


def targets(boxes,gt):
    size = boxes[:,2:4]-boxes[:,:2]
    mid = (boxes[:,2:4]+boxes[:,:2])*.5
    return np.column_stack((((gt[2:]+gt[:2])*.5-mid)/size, np.log((gt[2:]-gt[:2])/size)))


def adjust(boxes, delta):
    size = boxes[:,2:4]-boxes[:,:2]
    mid = (boxes[:,2:4]+boxes[:,:2])*.5+size*delta[:,:2].clip(-.4,.4)
    radius = size*np.exp(delta[:,2:4].clip(-.65,.65))*.5
    return np.column_stack((mid-radius,mid+radius)).clip(0,1)


def matched(box, truth):
    if box is None or truth is None:
        return 0.
    return float(intersection(np.array([box]),np.array([truth]))[0,0])


def choose(feats, output, temporal):
    """The detector and history prior never train the patch scorer on synthetic box coordinates."""
    if not len(feats):
        return None
    require(output.shape==(len(feats),5) and np.isfinite(output).all())
    probs = feats[:,4:6]
    score = output[:,0] + .55*np.log(.0001+probs.max(axis=1)) + .16*np.log(.0001+probs.min(axis=1))
    if temporal:
        past = feats[:,6:].max(axis=1)
        score = score-.35*np.log1p(100*past)
    i = int(score.argmax())
    refined = adjust(feats[i:i+1,:4],output[i:i+1,1:])[0]
    return dict(score=float(score[i]),box=refined.tolist(),before=feats[i,:4].tolist())


@torch.inference_mode()
def predict(model,views,device,temporal):
    model.eval()
    results = []
    for start in range(0,len(views),24):
        frames = views[start:start+24]
        images = [im for f,im,stable in frames if len(f) and (not temporal or stable)]
        if not images:
            results.extend([None]*len(frames))
            continue
        tensor = torch.from_numpy(np.concatenate(images)).to(device)
        z = torch.cat([model(batch) for batch in tensor.split(512)]).cpu().numpy()
        n = 0
        for feats,_,stable in frames:
            if not len(feats) or (temporal and not stable):
                results.append(None)
                continue
            results.append(choose(feats,z[n:n+len(feats)],temporal))
            n += len(feats)
        require(n==len(z))
    return results
