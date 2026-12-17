"""Secondary cross-date geometry audit. No labels, predictions, or learned features."""
from collections import defaultdict
import argparse
import json
from pathlib import Path

from scripts.fire_external_fetch import save,sha


def assess(points_a,points_b):
    """Require a coherent displacement over dispersed parts of the scene."""
    import numpy as np
    if len(points_a)!=len(points_b):
        raise ValueError('Mismatched feature lists')
    pairs=len(points_a)
    if pairs<20:
        return dict(status='inconclusive',matches=pairs)
    a,b=np.asarray(points_a),np.asarray(points_b)
    shift=b-a
    median=np.median(shift,axis=0)
    similar=np.linalg.norm(shift-median,axis=1)<=.012
    accepted=a[similar]
    cells={(int(x*4),int(y*3)) for x,y in accepted}
    movement=float(np.abs(median).max())
    stable=(len(accepted)>=max(20,.6*pairs) and len(cells)>=4 and
            np.ptp(accepted[:,0])>=.24 and np.ptp(accepted[:,1])>=.10)
    status='inconclusive'
    if stable and movement<=.08:
        status='close' if movement<=.015 else 'small_shift'
    return dict(status=status,matches=pairs,inliers=len(accepted),cells=len(cells),
                max_axis_shift_fraction=round(movement,5))


def features(raw):
    import cv2
    import numpy as np
    gray=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_GRAYSCALE|cv2.IMREAD_IGNORE_ORIENTATION)
    h,w=gray.shape
    w,h=1024,round(1024*h/w)
    gray=cv2.resize(gray,(w,h),interpolation=cv2.INTER_AREA)
    mask=np.zeros_like(gray)
    mask[h//20:-h//20,w//20:-w//20]=255
    norm=cv2.createCLAHE(clipLimit=2.0,tileGridSize=(8,8)).apply(gray)
    points,desc=cv2.SIFT_create(nfeatures=1400,contrastThreshold=.02).detectAndCompute(norm,mask)
    return [(p.pt[0]/w,p.pt[1]/h) for p in points],desc


def compare(raw_a,raw_b):
    import cv2
    a,p=features(raw_a)
    b,q=features(raw_b)
    if min(len(a),len(b))<2:
        return assess([],[])
    def direction(x,y):
        nearest=cv2.BFMatcher(cv2.NORM_L2).knnMatch(x,y,k=2)
        return {(m.queryIdx,m.trainIdx) for m,n in nearest if m.distance<.72*n.distance}
    back=direction(q,p)
    pairs=sorted((i,j) for i,j in direction(p,q) if (j,i) in back)
    return assess([a[i] for i,_ in pairs],[b[j] for _,j in pairs])


def run(root):
    import cv2
    cv2.setNumThreads(1)
    raw=(root/'inputs.json').read_bytes()
    if json.loads((root/'lock.json').read_bytes())['files']['inputs.json']!=sha(raw):
        raise ValueError('Input digest mismatch')
    groups=defaultdict(list)
    for row in json.loads(raw):
        if row['split'] in ('matched','extended'):
            groups[row['group']].append(row)
    facts={}
    for identity,rows in groups.items():
        if len(rows)!=2:
            raise ValueError('Pair missing')
        frames=[]
        for r in rows:
            data=(root/r['file']).read_bytes()
            if sha(data)!=r['sha256']:
                raise ValueError('Image digest mismatch')
            frames.append(data)
        facts[identity]=dict(split=rows[0]['split'],**compare(*frames))
    save(root/'geometry.json',dict(inputs=sha(raw),code=sha(Path(__file__).read_bytes()),groups=facts))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    run(parser.parse_args().directory)
