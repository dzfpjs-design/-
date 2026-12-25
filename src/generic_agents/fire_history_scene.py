"""Conservative background check for original JPEGs requested during human review."""
from io import BytesIO

from PIL import Image

from .fire_watch_focus import compact
from .smoke_sequence import _aligned


def descriptor(raw):
    # Do not load a full-size image until its header has passed the camera limits.
    with Image.open(BytesIO(raw)) as image:
        w,h = image.size
        if (image.format != 'JPEG' or w < 192 or h < 128 or w > 4096 or h > 4096
                or w*h > 4096*2160 or image.getexif().get(274,1) != 1):
            return None
        gray = image.convert('L').resize((192,128), Image.Resampling.LANCZOS).tobytes()
    # Signed spatial gradients retain edge direction under global exposure changes.
    # Keep only interior cells, away from station names, timestamp text and borders.
    cells = {}
    for cy in range(1,7):
        for cx in range(1,11):
            edges = []
            for y in range(16*cy+1, 16*cy+16, 2):
                for x in range(16*cx+1, 16*cx+16, 2):
                    i = y*192+x
                    edges.extend((gray[i+1]-gray[i-1],gray[i+192]-gray[i-192]))
            power = sum(v*v for v in edges)
            if power >= 64*len(edges):
                cells[cx,cy] = (edges,power)
    return (w,h),cells,gray


def _registered(a,b,hits):
    # A nearly horizontal skyline can still look similar after a pan. If
    # sliding in any direction improves the match, keep the pair out.
    def agreement(dx,dy):
        dot = first = second = 0
        for x,y in hits:
            for i in range(y*16+2,y*16+16,3):
                for j in range(x*16+2,x*16+16,3):
                    k = i*192+j
                    m = k+dx+192*dy
                    for step in (1,192):
                        p,q = a[k+step]-a[k-step],b[m+step]-b[m-step]
                        first += p*p
                        second += q*q
                        dot += p*q
        return dot / (max(first*second,1)**.5)
    identity = agreement(0,0)
    return identity >= .60 and all(identity > agreement(x,y)+.015
                                    for x,y in ((1,0),(-1,0),(0,1),(0,-1)))


def comparable(current, prior, box, old):
    """Require matching background outside both possible smoke regions."""
    if not (current and prior and current[0] == prior[0] and current[2] != prior[2]
            and compact(box) and compact(old)
            and _aligned(box,old,.4)):
        return False
    a,b = current[1],prior[1]
    hits,available,shared = [],0,0
    for x,y in a.keys() | b.keys():
        if any(x/12 <= u and (x+1)/12 >= l and y/8 <= v and (y+1)/8 >= t for l,t,u,v in (box,old)):
            continue
        available += 1
        if (x,y) not in a or (x,y) not in b:
            continue
        shared += 1
        first,n = a[x,y]
        second,m = b[x,y]
        dot = sum(f*g for f,g in zip(first,second))
        if dot >= .62*(n*m)**.5:
            hits.append((x,y))
    return (len(hits) >= 8 and len(hits)*3 >= available and len(hits)*3 >= 2*shared
            and len({x for x,_ in hits}) >= 5 and len({y for _,y in hits}) >= 2
            and _registered(current[2],prior[2],hits))
