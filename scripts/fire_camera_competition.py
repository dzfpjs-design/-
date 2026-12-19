"""Diagnostic only. Given the annotated size, count competing changes across a whole picture."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
import argparse

import cv2
import numpy as np

from scripts.fire_camera_contrast import files,views,VIEWS
from scripts.fire_feature_maps import seal
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import source


def field(img,w,h):
    # Both windows have the same centre, including for odd widths.
    height,width = img.shape
    px,py = max(1,w//2),max(1,h//2)
    require(0<w<=width and 0<h<=height)
    def average(dx,dy):
        # Reflecting edges is only used for the diagnostic search. Every
        # competing window receives identical treatment at the same border.
        return cv2.boxFilter(img,cv2.CV_32F,(dx,dy),borderType=cv2.BORDER_REFLECT)
    small = average(w,h)
    large = average(w+2*px,h+2*py)
    return (small-large)*((w+2*px)*(h+2*py)/((w+2*px)*(h+2*py)-w*h))


def compete(history,now,box):
    # A location counts only if its centre is inside the mark. Every
    # *disjoint* outside tile contributes at most one stronger competitor.
    require(len(history)==3 and all(im.shape==now.shape for im in history))
    height,width = now.shape
    x1,y1,x2,y2 = np.array(box)*[width,height,width,height]
    w,h = max(1,round(x2-x1)),max(1,round(y2-y1))
    a,b,c = [field(img,w,h) for img in history]
    median = np.maximum(np.minimum(a,b),np.minimum(np.maximum(a,b),c))
    delta = np.abs(field(now,w,h)-median)
    xs = np.arange(width)+(w%2)/2
    ys = np.arange(height)+(h%2)/2
    xx = np.flatnonzero((xs>=x1)&(xs<x2))
    yy = np.flatnonzero((ys>=y1)&(ys<y2))
    require(len(xx) and len(yy))
    best = float(delta[np.ix_(yy,xx)].max())
    # Exclude tiles touching the reference box and one target width around it.
    # Ties are not credited as unique hits.
    by,bx = np.nonzero(delta>=best)
    step_x,step_y = max(w,8),max(h,8)
    left,top = (bx//step_x)*step_x,(by//step_y)*step_y
    away = (left+step_x<=x1-w)|(left>=x2+w)|(top+step_y<=y1-h)|(top>=y2+h)
    count = len(np.unique(top[away].astype(np.int64)*width+left[away]))
    return dict(size=[w,h],strongest=best,competing_tiles=count)


def audit(root,encoded,dest):
    cv2.setNumThreads(1)
    parts = source(root)
    for name,pack in files(root,encoded,dest):
        if name not in parts:
            continue
        data = parts[name]
        prior = defaultdict(list)
        work = []
        for i,t in sorted(enumerate(data),key=lambda p:p[1]['stamp']):
            group = prior[t['group'],tuple(t['size'])]
            if t['box'] and 0<=t['t']<=60:
                ids = [j for j in group if 20<=t['stamp']-data[j]['stamp']<=240][-3:]
                work.append((i,ids))
            group.append(i)

        def analyze(job):
            i,ids = job
            item = data[i]
            answers = {}
            if len(ids)==3:
                streams = [views(root,pack,j,data[j]) for j in ids+[i]]
                for key,*images in zip(VIEWS,*streams,strict=True):
                    arrays = [np.asarray(im) for im in images]
                    answers[key] = compete(arrays[:-1],arrays[-1],item['box'])
            return dict(index=i,second=item['t'],prior=ids,results=answers)

        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(analyze,work))
        print(name,len(results),seal(dest/('search-'+name+'.json'),results),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('root','encoded','dest'):
        parser.add_argument(arg,type=Path)
    args = parser.parse_args()
    audit(args.root.resolve(),args.encoded,args.dest)
