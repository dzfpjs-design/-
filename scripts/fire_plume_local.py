"""Causal camera-local prominence, paired detector support and plume extents."""
from collections import deque
import math
import numpy as np
import cv2

from scripts.fire_onset_rank import iou
from scripts.fire_onset import require

COUNT = 12
HISTORY = 12
LOCAL = np.ones((11,11),np.uint8)


def decode(output,x,y):
    _,h,w = output.shape
    _,dx,dy,lw,lh = output[:,y,x].tolist()
    a,b = [8*math.exp(max(-3,min(4,v))) for v in (lw,lh)]
    cx,cy = x+.5+dx*a,y+.5+dy*b
    box = [max(0.,(cx-.5*a)/w),max(0.,(cy-.5*b)/h),
           min(1.,(cx+.5*a)/w),min(1.,(cy+.5*b)/h)]
    return box if box[0]<box[2] and box[1]<box[3] else None


def geometry(box):
    l,t,r,b = box
    return (l+r)/2,(t+b)/2,r-l,b-t


def support(box, detections):
    """Require spatial agreement. A high score elsewhere must not lift this site."""
    cx,cy,w,h = geometry(box)
    best = (0.,0.,box)
    for prob,other in detections:
        a,b,c,d = other
        overlap = iou(box,other)
        if not (overlap>=.1 or (a<=cx<=c and b<=cy<=d)):
            continue
        ox,oy,u,v = geometry(other)
        shift = ((cx-ox)/max(w,u))**2 + ((cy-oy)/max(h,v))**2
        value = prob*math.exp(-2.*shift)
        if value > best[0]:
            best = (value,overlap,other)
    return best


def peaks(logits):
    pooled = cv2.dilate(logits,LOCAL)
    ids = np.flatnonzero(logits==pooled)
    # Ties on a plateau have deterministic raster order and share a single location.
    ranked = ids[np.argsort(-logits.ravel()[ids],kind='stable')]
    selected = []
    for i in ranked:
        y,x = divmod(int(i),logits.shape[1])
        if all(max(abs(x-u),abs(y-v))>5 for u,v in selected):
            selected.append((x,y))
        if len(selected)==COUNT:
            break
    return pooled,selected


def shape(logits,x,y):
    """Multiscale spread around the maximum. Preserve truncated shapes at image edges."""
    h,w = logits.shape
    v = float(logits[y,x])
    result = []
    for radius in (2,6,14):
        tile=logits[max(0,y-radius):min(h,y+radius+1),max(0,x-radius):min(w,x+radius+1)]
        delta = v-tile
        result.extend((delta.mean(),delta.std(),(delta<1.).mean(),(delta<2.).mean()))
    return result


class Background:
    """A failed read, a gap or a view change invalidates the entire rolling state."""
    def __init__(self):
        self.past = deque(maxlen=HISTORY)
        self.previous = None

    def step(self, row, output, detections):
        stream = row['group'], tuple(row['size'])
        stamp = row['stamp']
        if self.previous:
            old,when = self.previous
            if old==stream:
                require(stamp>when, 'Reversed camera timeline')
            if old!=stream or not 30<=stamp-when<=150:
                self.past.clear()
        self.previous = (stream,stamp)
        if output is None:
            self.past.clear()
            return []
        require(output.ndim==3 and output.shape[0]==5 and np.isfinite(output).all(),'Invalid model response')
        logits = output[0]
        pool,locations = peaks(logits)
        scores = np.array([float(logits[y,x]) for x,y in locations])
        previous = [p for p in self.past if 90 < stamp-p[0] <= 840]
        recent = [p for p in self.past if stamp-p[0]<=90]
        ready = len(previous)>=3
        top = math.ceil(logits.size*.005)
        q995 = float(np.partition(logits.ravel(),-top)[-top])
        result = []
        for j,(x,y) in enumerate(locations):
            box = decode(output,x,y)
            if not box:
                continue
            cx,cy,w,h = geometry(box)
            val = scores[j]
            remote = [s for (u,v),s in zip(locations,scores,strict=True) if max(abs(u-x),abs(v-y))>10]
            runner = remote[0] if remote else val
            old = sorted(float(p[1][y,x]) for p in previous)
            # The immediate predecessor may already show the same emerging plume.
            # It is measured separately and cannot become its own background.
            local = old[-2] if ready else q995
            old_peak = sorted(p[2] for p in previous)[len(previous)//2] if ready else scores[0]
            near = max((float(p[1][y,x]) for p in recent),default=q995)
            prob,agree,pair = support(box,detections)
            prior = sorted((support(box,p[3])[0] for p in previous),reverse=True)
            static = prior[1] if ready else 0.
            similarity = max((support(box,p[3])[0] for p in recent),default=0.)
            # Keep an absolute score term. In a quiet scene a noise maximum
            # cannot qualify solely through a ratio against a small denominator.
            prominence = val + .45*(val-runner) + .35*(val-q995)
            if ready:
                prominence += .45*(val-local) + .2*(val-old_peak)
            joint = prominence + .65*math.log1p(100*prob) - .55*math.log1p(100*static)
            ox,oy,a,b = geometry(pair)
            features = [val,val-runner,val-scores[0],val-q995,logits.mean(),logits.std(),q995,
                        val-local,val-old_peak,val-near,near-local,ready,
                        prob,agree,similarity,static,math.log((.01+prob)/(.01+static)),
                        math.log(w),math.log(h),math.log(a/w),math.log(b/h),
                        (ox-cx)/w,(oy-cy)/h,*shape(logits,x,y)]
            result.append(dict(box=box, pair=pair, peak=float(val), prominence=float(prominence),
                               joint=float(joint), features=[float(z) for z in features]))
        self.past.append((stamp,pool,scores[0],detections))
        return result
