"""Local background prediction for compressed fixed-camera video, no labels or future frames."""
from dataclasses import dataclass

import cv2
import numpy as np

from scripts.fire_native_windows import displacement, prepare

SIZE = (480,320)
LAGS = (60,180,300,420,540,660)
RADII = (2,5,10,20)
KEEP = 16
MARGIN = 53
FIELDS = 59


@dataclass
class Scene:
    stamp: int
    digest: str
    gray: np.ndarray
    small: np.ndarray


def image(raw, size, stamp, digest):
    bgr = cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if bgr is None or list(bgr.shape[1::-1])!=size:
        raise ValueError('Invalid picture')
    return Scene(stamp,digest,cv2.cvtColor(bgr,cv2.COLOR_BGR2GRAY),
                 cv2.resize(bgr,SIZE,interpolation=cv2.INTER_AREA))


def earlier(now, history):
    """Use at most one distinct receipt in each strictly disjoint time interval."""
    if any(s.stamp>=now.stamp for s in history):
        raise ValueError('Noncausal history')
    seen = {now.digest}
    old = []
    for lag in LAGS:
        options = [s for s in history if s.gray.shape==now.gray.shape and s.digest not in seen
                   and abs(now.stamp-s.stamp-lag)<=MARGIN]
        if options:
            pick = min(options,key=lambda s:(abs(now.stamp-s.stamp-lag),s.stamp))
            old.append(pick)
            seen.add(pick.digest)
    return old


def _gray(small):
    return cv2.cvtColor(small,cv2.COLOR_BGR2GRAY).astype(np.float32)


def blur(x, side):
    return cv2.blur(x,(side,side),borderType=cv2.BORDER_REFLECT)


def innovation(maps,side,outer):
    """Predict an exposure change on the surrounding ring, independently of the center.

    The center can contain both bright and dark residuals, so retain their energy
    even if the signed difference cancels out. Subtract historical noise power.
    """
    area = (side/outer)**2
    core = [blur(x,side) for x in maps]
    ring = [(blur(x,outer)-area*y)/(1-area) for x,y in zip(maps,core,strict=True)]
    a,b,aa,ab,bb,_ = ring
    var = np.maximum(aa-a*a,0)
    slope = np.clip((ab-a*b)/(var+4.),-.5,.5)
    bias = b-slope*a

    def power(moment):
        p,q,pp,pq,qq,_ = moment
        return np.maximum(0,qq-2*slope*pq+slope*slope*pp-2*bias*(q-slope*p)+bias*bias)

    inner = np.sqrt(power(core))
    residual = np.sqrt(power(ring))
    noise = np.sqrt(np.maximum(core[-1],0))
    return inner/(1.5+residual+.5*noise),inner,residual,noise,slope


def peaks(statistic,side):
    local = cv2.dilate(statistic,np.ones((side,side),np.uint8))
    border = max(8,side//2+1)
    candidates = (statistic==local)&(statistic>.18)
    candidates[:max(22,border)]=False
    candidates[-border:]=False
    candidates[:,:border]=False
    candidates[:,-border:]=False
    y,x = np.where(candidates)
    positions = np.argsort(-statistic[y,x],kind='stable')[:KEEP]
    return list(zip(y[positions],x[positions],strict=True))


def proposals(current, aligned):
    """Peaks of signed temporal changes, discounted by each location's own variability."""
    now = _gray(current)
    past = np.stack([_gray(s) for s in aligned])
    older = past[1:]
    background = older.mean(0)
    delta = now-background
    motion = now-past[0]
    prior = past[0]-background
    # Noise estimated solely from history. Separate dark and light plumes.
    noise = np.mean(np.abs(older-background),0)
    edges = np.abs(background-blur(background,3))
    current_edges = np.abs(now-blur(now,3))
    tint = current[:,:,0].astype(np.float32)-current[:,:,2]
    old = np.mean(aligned[1:],axis=0,dtype=np.float32)
    tint_delta = tint-(old[:,:,0]-old[:,:,2])
    common = (noise,edges,current_edges,background,now,tint,tint_delta)
    maps = (background,delta,background**2,background*delta,delta**2,older.var(0))
    results = []
    for radius in RADII:
        side = radius*2+1
        outer = side*4+1
        contrast = blur(delta,side)-blur(delta,outer)
        rising = blur(motion,side)-blur(motion,outer)
        scatter = 2.+blur(noise,side)+.35*blur(edges,side)
        statistic = (np.abs(contrast)+.25*np.maximum(0,rising*np.sign(contrast)))/scatter
        energy = innovation(maps,side,outer)
        light = peaks(statistic,side)
        more = [pos for pos in peaks(energy[0],side) if pos not in light]
        if not light and not more:
            continue
        y,x = np.array(light+more).T
        points = []
        for f in common+(delta,motion,prior):
            a,b = blur(f,side)[y,x],blur(f,outer)[y,x]
            points.extend((a,a-b))
        points.extend((statistic[y,x],np.r_[np.arange(len(light)),np.arange(len(more))],
                       np.full_like(x,side),np.r_[np.zeros(len(light)),np.ones(len(more))]))
        points.extend(layer[y,x] for layer in energy)
        # Coordinates are only used to extract patches and draw boxes.
        geo = np.stack([(x+.5)/SIZE[0],(y+.5)/SIZE[1],
                        np.full(len(x),side/SIZE[0]),np.full(len(y),side/SIZE[1])],axis=1)
        results.append(np.concatenate([geo,np.stack(points,axis=1)],axis=1))
    return np.concatenate(results).astype(np.float32) if results else None


def surround(samples, shell):
    """Ridge model fitted on an outer ring only. A plume in the center must not fit itself."""
    design = samples[:,:,1:].astype(np.float64)
    base = design.mean(2)
    y = samples[:,:,0]-base
    # A bias absorbs camera exposure. Ridge pulls excess coefficients towards zero.
    x = design-base[:,:,None]
    x = np.concatenate((x,np.full_like(base[:,:,None],16.)),axis=-1)
    a,b = x[:,shell],y[:,shell]
    transposed = a.transpose(0,2,1)
    penalty = np.eye(x.shape[-1])*len(a[0])*4.
    penalty[-1,-1] = .01
    w = np.linalg.solve(transposed@a+penalty,transposed@b[:,:,None])
    residual = y-(x@w)[:,:,0]
    scale = 1.5+np.median(np.abs(residual[:,shell]),axis=1)
    return residual,scale


def refine(picks, aligned):
    """Sample registered full resolution images, independently of the coarse peak map."""
    grid = np.arange(-8,9,dtype=np.float32)/5
    u,v = [a.ravel() for a in np.meshgrid(grid,grid)]
    outer = np.maximum(np.abs(u),np.abs(v))
    shell = outer>=1.0
    center = outer<=.4
    features = []
    for ratio in (1.,2.):
        x = picks[:,0,None]+ratio*picks[:,2,None]*u
        y = picks[:,1,None]+ratio*picks[:,3,None]*v
        channels = []
        for scene,shift in aligned:
            h,w = scene.gray.shape
            xx,yy = x*w-.5-shift[0],y*h-.5-shift[1]
            channels.append(cv2.remap(scene.gray,xx.astype(np.float32),yy.astype(np.float32),
                                      cv2.INTER_LINEAR,borderMode=cv2.BORDER_REFLECT))
        values = np.stack(channels,axis=2).astype(np.float32)
        residual,scale = surround(values,shell)
        inner = residual[:,center]
        previous = values[:,:,1:]
        contrast = values[:,:,0]-previous.mean(2)
        previous_noise = previous.std(2)
        now = values[:,center,0]
        before = previous[:,center].mean(2)
        # Add no camera, time, location, archive or detector identity as a predictor.
        features.extend([scale,inner.mean(1)/scale,np.abs(inner.mean(1))/scale,
                         inner.std(1)/scale,np.mean(inner>scale[:,None]*2,1),
                         np.mean(inner<-scale[:,None]*2,1),
                         (now.std(1)+1)/(before.std(1)+1),
                         ((before-before.mean(1,keepdims=True))*inner).mean(1)/(1+before.var(1)),
                         np.abs(residual[:,shell]).mean(1)/scale,
                         np.abs(residual[:,(outer>.4)&~shell]).mean(1)/scale,
                         previous_noise[:,center].mean(1),previous_noise[:,shell].mean(1),
                         contrast[:,center].mean(1)-contrast[:,shell].mean(1)])
    result = np.column_stack([picks,*features]).astype(np.float32)
    if not np.isfinite(result).all():
        raise ValueError('Invalid local background')
    return result


def score_frame(now, history):
    old = earlier(now,history)
    if len(old)<4:
        return 'history',[],None
    points = prepare(now.gray)
    full = [(now,(0,0))]
    prior = []
    for ref in old:
        shift = displacement(now.gray,ref.gray,points)
        if shift is None:
            continue
        full.append((ref,shift))
        dx,dy = shift*np.array(SIZE)/now.gray.shape[::-1]
        prior.append(cv2.warpAffine(ref.small,np.float32([[1,0,dx],[0,1,dy]]),SIZE,
                                    dst=now.small.copy(),borderMode=cv2.BORDER_TRANSPARENT))
    stamps = [s.stamp for s,_ in full[1:]]
    if len(prior)<4:
        return 'alignment',stamps,None
    peaks = proposals(now.small,prior)
    if peaks is None:
        return 'quiet',stamps,None
    return 'ok',stamps,refine(peaks,full)
