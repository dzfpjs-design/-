"""Offline, strictly causal same-view background estimation for minute-spaced photographs."""
from dataclasses import dataclass

import cv2
import numpy as np

from scripts.fire_onset import require, shift

SIZE = (768, 512)
W, H = 384, 256
MIN_HISTORY = 5
HISTORY = 8
SCALES = ((6,5), (10,7), (16,11), (26,17), (41,26))
LIMIT = 10


@dataclass
class Photo:
    sha: str
    stamp: int
    camera: str
    size: tuple
    gray: np.ndarray
    small: np.ndarray
    color: np.ndarray


def photo(data, row):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(image is not None, "Unreadable source")
    size = tuple(image.shape[1::-1])
    require(min(size) >= 128 and (not row.get("size") or list(size) == row["size"]), "Changed image shape")
    pixels = cv2.resize(image, SIZE, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    return Photo(row["digest"], row["stamp"], row["group"], size,
                 gray, cv2.pyrDown(gray), cv2.pyrDown(pixels))


def follows(a, b):
    return (a.camera == b.camera and a.size == b.size and a.sha != b.sha
            and 30 <= b.stamp-a.stamp <= 120)


def coefficients(history, current, rank=2):
    """Infer background variation on coarse pixels. Keep rare, large changes out of the fit."""
    require(rank in (0,2) and MIN_HISTORY-1 <= len(history) <= HISTORY-1, "Invalid reference count")
    def flatten(gray):
        return cv2.resize(gray, (96,64), interpolation=cv2.INTER_AREA)[2:-2,2:-2].ravel()
    past = np.array([flatten(p) for p in history], dtype=np.float64)
    mean = past.mean(axis=0)
    deviation = past-mean
    n = len(mean)
    energy, directions = np.linalg.eigh(deviation @ deviation.T / n)
    modes = directions[:, -rank:][:, energy[-rank:] > .5] if rank else directions[:, :0]
    basis = modes.T @ deviation
    design = np.vstack((np.ones(n), (mean-128)/64, basis))
    residual = flatten(current) - mean
    weight = np.ones(n)
    penalty = np.diag([.02, .2] + [1.]*len(basis))*n
    for _ in range(3):
        weighted = design*weight
        beta = np.linalg.solve(weighted @ design.T + penalty, weighted @ residual)
        error = residual - beta @ design
        weight = np.minimum(1., max(2., 2.5*np.median(np.abs(error))) / (np.abs(error)+1.e-6))
    gain = float(np.clip(beta[1]/64, -.2, .2))
    adjustment = modes @ beta[2:]
    adjustment /= max(1., np.abs(adjustment).sum()/2.)
    weights = (1.+gain)/len(history) + adjustment
    offset = float(np.clip(beta[0], -32.,32.) - gain*128)
    require(np.isfinite(weights).all() and np.isfinite(offset), "Non-finite background")
    return weights, offset, len(basis)


def aligned(past, current):
    """Use only registered exposures. The closest one never builds the background."""
    require(MIN_HISTORY <= len(past) <= HISTORY and
            len({p.sha for p in [*past, current]}) == len(past)+1 and
            all(follows(a,b) for a,b in zip(past, [*past[1:],current])),
            "Broken camera history")
    good = []
    for frame in reversed(past):
        movement = shift(current.small, frame.small)
        if movement is None:
            break
        x, y = movement
        good.append(cv2.warpAffine(frame.gray, np.float32([[1,0,x],[0,1,y]]), SIZE,
                    dst=current.gray.copy(), borderMode=cv2.BORDER_TRANSPARENT))
    return good


def averages(array, x, y, w, h):
    """Vectorized mean for clipped integral-image rectangles."""
    x0, y0 = np.maximum(0,x-w//2), np.maximum(0,y-h//2)
    x1, y1 = np.minimum(W,x+(w+1)//2), np.minimum(H,y+(h+1)//2)
    total = array[y1,x1] - array[y0,x1] + array[y0,x0] - array[y1,x0]
    return total / ((x1-x0)*(y1-y0))[:,None]


def proposals(current, aligned_frames, rank):
    nearest, *history = aligned_frames
    weights, offset, used = coefficients(history, current.gray, rank)
    data = np.array([cv2.pyrDown(v) for v in history], dtype=np.float32)
    ref = (weights.astype(np.float32) @ data.reshape(len(data),-1)).reshape(H,W)+offset
    drift = np.std(data,axis=0)
    now = current.small.astype(np.float32)
    previous = cv2.pyrDown(nearest).astype(np.float32)
    def normalize(d):
        base = cv2.resize(cv2.resize(d,(12,8),interpolation=cv2.INTER_AREA),(W,H))
        return d-cv2.GaussianBlur(base,(0,0),3.)
    difference = normalize(now-ref)
    recent = normalize(now-previous)
    old = difference-recent
    detail = np.abs(now-cv2.GaussianBlur(now,(5,5),1.))
    texture = np.abs(ref-cv2.GaussianBlur(ref,(5,5),1.))
    b,g,r = cv2.split(current.color.astype(np.float32))
    mix = np.stack([now, now*now, ref, difference, np.abs(difference), difference*difference,
                    np.abs(recent), recent, old, np.abs(old), difference*recent, drift,
                    detail, texture, detail-texture, b-r, g-(b+r)*.5],axis=2)
    integrals = cv2.integral(mix, sdepth=cv2.CV_64F)
    choices = []
    normal = np.dstack((difference, drift, recent))
    for w,h in SCALES:
        mid = cv2.blur(normal,(w,h))
        wide = cv2.blur(normal,(3*w,3*h))
        strength = ((np.abs(mid[:,:,0]-wide[:,:,0])+.35*np.abs(mid[:,:,2]-wide[:,:,2]))
                    / (1.5+mid[:,:,1]+.25*wide[:,:,1]))
        # Keep input captions and artificial registration borders out of candidate generation.
        strength[:max(13,h//2),:] = 0
        strength[-max(12,h//2):,:] = 0
        strength[:,:max(10,w//2)] = 0
        strength[:,-max(10,w//2):] = 0
        peak = cv2.dilate(strength, np.ones((h|1,w|1),np.uint8))
        y,x = np.nonzero((strength == peak) & (strength > 0))
        if not len(x):
            continue
        keep = np.argsort(-strength[y,x], kind="stable")[:LIMIT]
        x,y = x[keep],y[keep]
        mid = averages(integrals,x,y,w,h)
        inner = averages(integrals,x,y,max(2,w//2),max(2,h//2))
        outer = averages(integrals,x,y,w*3,h*3)
        X = np.column_stack((np.full(len(x), w), strength[y,x], mid, inner-mid, mid-outer,
                              mid[:,1]-mid[:,0]**2, mid[:,5]-mid[:,3]**2,
                              mid[:,3]/(mid[:,11]+1.5), (mid[:,12]+1.)/(mid[:,13]+1.)))
        for i,(u,v) in enumerate(zip(x.tolist(), y.tolist(), strict=True)):
            box = [(u-w//2)/W, (v-h//2)/H, (u+(w+1)//2)/W, (v+(h+1)//2)/H]
            choices.append(dict(box=box, features=np.round(X[i],5).tolist()))
    return dict(rank=used, choices=choices)


class History:
    def __init__(self):
        self.past = []

    def observe(self, current):
        if self.past and (not follows(self.past[-1], current) or
                          any(p.sha == current.sha for p in self.past)):
            self.past.clear()
        past, self.past = self.past, [*self.past,current][-HISTORY:]
        result = dict(key=current.sha, stamp=current.stamp, history=[p.sha for p in past],
                      registered=0, state="history", outputs={})
        if len(past) >= MIN_HISTORY:
            previous = aligned(past, current)
            result["registered"] = len(previous)
            if len(previous) < MIN_HISTORY:
                result["state"] = "unstable"
            else:
                result["outputs"] = {tag:proposals(current, previous, rank)
                                     for tag,rank in (("mean",0),("adaptive",2))}
                result["state"] = "available"
        return result
