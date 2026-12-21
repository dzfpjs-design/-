"""Causal rising-patch search for low-contrast development videos. No alert or label authority."""
from __future__ import annotations

from collections import deque
from types import SimpleNamespace

import cv2
import numpy as np

from generic_agents.smoke_fixed_view import landmarks, same_background

WIDTH, HEIGHT = 640, 360
POLICY = dict(input_hz_max=1, gap_ms=6000, view='adjacent_and_anchor', grid=[WIDTH,HEIGHT],
              reference_ms=36000, short_ms=12000, tolerance_ms=3000, stack_ms=5000,
              persistence_ms=20000, min_samples=3, span_ms=8000, score=5., margin=1.3,
              support_ms=4000, max_support_ms=12000, radius=8, footprint=[44,26])


def _blur(image, n):
    return cv2.blur(image,(n,n))


def field(previous, current):
    """Expansion, upward motion and local brightening. No absolute image location as input."""
    def highpass(v):
        return (v-_blur(v,35))*8

    # Backward flow uses today's pixel coordinates. Return the direction of travel.
    flow = -cv2.calcOpticalFlowFarneback(highpass(current), highpass(previous),
                                        None,.5,2,15,5,5,1.1,0)
    x,y = cv2.split(_blur(flow,13))
    spread = x[:,14:]-x[:,:-14]
    divergence = spread[7:-7,:]+y[14:,7:-7]-y[:-14,7:-7]
    weight = (1+np.maximum(-y,0))/(1+cv2.magnitude(x,y))
    change = current-previous
    rise = np.maximum(_blur(change,13)-_blur(change,65),0)
    light = np.clip(_blur(current,13)-_blur(current,39),0,3)
    evidence = weight*rise*light
    evidence[7:-7,7:-7] *= np.maximum(divergence,0)
    # Never treat the masked time strip or extrapolated image margins as a plume.
    evidence[:20] = evidence[-34:] = evidence[:,:24] = evidence[:,-24:] = 0
    return evidence[::2,::2].copy()


def peak(values):
    y,x = np.unravel_index(values.argmax(),values.shape)
    top = float(values[y,x])
    if top<=0:
        return None
    rest = values.copy()
    rest[max(0,y-7):y+8,max(0,x-11):x+12] = 0
    return (int(x)*2,int(y)*2),top,float(rest.max())


def point_box(point):
    x,y = point
    return [(x-22)/WIDTH,(y-13)/HEIGHT,(x+22)/WIDTH,(y+13)/HEIGHT]


class Search:
    """One instance per source, pose and authorization. Score from past and current frames only."""

    def __init__(self, lag_ms=36000):
        if lag_ms not in (POLICY['reference_ms'],POLICY['short_ms']):
            raise ValueError('Unsupported reference interval')
        self.lag = lag_ms
        self.scores = deque()
        self.tracks = deque()
        self.clear()

    def clear(self):
        self.scores.clear()
        self.tracks.clear()

    def inspect(self, t, current, references):
        # Never use a reference frame whose capture time lies ahead of this observation.
        past = [(abs(t-u-self.lag),u,a) for u,a in references if u<t and
                abs(t-u-self.lag)<=POLICY['tolerance_ms']]
        if not past:
            self.clear()
            return dict(state='warming')
        _,u,earlier = min(past,key=lambda v:(v[0],v[1]))
        scores = field(earlier,current)
        if self.scores and t-self.scores[-1][0]>POLICY['gap_ms']:
            self.clear()
        self.scores.append((t,scores))
        while self.scores[0][0]<t-POLICY['persistence_ms']:
            self.scores.popleft()
        if len(self.scores)<POLICY['min_samples'] or t-self.scores[0][0]<POLICY['span_ms']:
            return dict(state='warming')
        candidate = peak(np.mean([f for _,f in self.scores],axis=0))
        result = dict(state='searched',reference_ms=u)
        if not candidate:
            self.tracks.clear()
            return result
        (x,y),value,other = candidate
        result.update(point=[x,y],score=value,other=other)
        if (value<POLICY['score'] or value<other*POLICY['margin']
                or scores[y//2,x//2]<=0):
            self.tracks.clear()
            return result
        while self.tracks and t-self.tracks[0][0]>POLICY['max_support_ms']:
            self.tracks.popleft()
        if any((x-a)**2+(y-b)**2>POLICY['radius']**2 for _,a,b in self.tracks):
            self.tracks.clear()
        self.tracks.append((t,x,y))
        if (len(self.tracks)>=POLICY['min_samples'] and
                t-self.tracks[0][0]>=POLICY['support_ms']):
            result.update(state='located',box=point_box((x,y)))
        return result


class Camera:
    """Reject duplicate or stale clocks, changes of viewpoint and loss of source continuity."""

    def __init__(self):
        self.lanes = dict(long=Search(POLICY['reference_ms']),short=Search(POLICY['short_ms']))
        self.photos = deque()
        self.history = deque()
        self.clear()

    def clear(self):
        self.anchor = self.last = self.at = self.scope = None
        self.history.clear()
        self.photos.clear()
        for lane in self.lanes.values():
            lane.clear()

    def add(self, scope, ms, image):
        try:
            return self._add(scope,ms,image)
        except Exception:
            self.clear()
            raise

    def _add(self, scope, ms, image):
        if not isinstance(scope,str) or not scope.strip() or type(ms) is not int or ms<0:
            raise ValueError('Missing source or media clock')
        reset = None
        if self.scope != scope:
            reset = 'source'
        elif ms<=self.at:
            self.clear()
            return dict(reset='clock')
        elif ms-self.at>POLICY['gap_ms']:
            reset = 'gap'
        elif ms-self.at<1000:
            return dict(skipped='rate')
        desc = SimpleNamespace(**landmarks(image))
        if not reset:
            if desc.pixels_sha256==self.last.pixels_sha256:
                self.clear()
                return dict(reset='duplicate')
            if not same_background(desc,self.last) or not same_background(desc,self.anchor):
                reset = 'view'
        if reset:
            self.clear()
            self.anchor = desc
        self.last,self.scope,self.at = desc,scope,ms
        grid = cv2.resize(image,(WIDTH,HEIGHT),interpolation=cv2.INTER_AREA)
        self.photos.append((ms,grid.mean(axis=2,dtype=np.float32)))
        while self.photos[0][0]<ms-POLICY['stack_ms']:
            self.photos.popleft()
        y = cv2.GaussianBlur(np.mean([v for _,v in self.photos],axis=0),(5,5),1.)
        result = {name:lane.inspect(ms,y,self.history) for name,lane in self.lanes.items()}
        if reset:
            result['reset'] = reset
        self.history.append((ms,y))
        while self.history[0][0]<ms-POLICY['reference_ms']-POLICY['tolerance_ms']:
            self.history.popleft()
        return result
