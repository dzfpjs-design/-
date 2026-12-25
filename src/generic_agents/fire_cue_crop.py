"""One context-preserving second look at an existing auxiliary region.

This is another view of the same pixels, never an independent observation.
The original whole-frame alert decision and original photograph stay untouched.
"""
from .fire_watch_focus import auxiliary,compact
from .smoke_sequence import _aligned,_box,_unit


def eligible(primary_score,secondary_score,secondary_box,threshold=.5):
    return bool(_unit(primary_score) and auxiliary(secondary_score,secondary_box,threshold)
                and primary_score < threshold)


def recheck(image_bgr,secondary_box,primary_callable,threshold=.5):
    import cv2
    import numpy as np
    anchor = compact(secondary_box)
    if (not anchor or not _unit(threshold) or not threshold or
            not isinstance(image_bgr,np.ndarray) or image_bgr.dtype!=np.uint8 or
            image_bgr.ndim!=3 or image_bgr.shape[2]!=3 or min(image_bgr.shape[:2])<4):
        raise ValueError('Invalid camera crop')
    h,w = image_bgr.shape[:2]
    x,y,u,v = anchor
    rw,rh = round(w*.75),round(h*.75)
    left = max(0,min(w-rw,round(((x+u)*w-rw)/2)))
    top = max(0,min(h-rh,round(((y+v)*h-rh)/2)))
    roi = image_bgr[top:top+rh,left:left+rw].copy()
    detail = cv2.addWeighted(roi,2,cv2.GaussianBlur(roi,(0,0),1.5),-1,0)
    score,box = primary_callable(detail)
    if not _unit(score):
        raise ValueError('Invalid crop score')
    mapped = None
    if local:=_box(box):
        a,b,c,d = local
        mapped = [(left+rw*a)/w,(top+rh*b)/h,(left+rw*c)/w,(top+rh*d)/h]
    confirmed = bool(score>=max(.5,threshold) and compact(mapped) and _aligned(anchor,mapped,.4))
    return dict(score=score,box=mapped,confirmed=confirmed)
