"""Development-only two-frame alternative. Never grants camera coverage or suppresses alarms."""
from collections import Counter, defaultdict
from pathlib import Path
import sys

import cv2
import numpy as np

from generic_agents.smoke_detector import _decode
from generic_agents.smoke_fixed_view import CameraView, landmarks, same_background
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_shift_match import estimate, prepare
from scripts.fire_watch_reference import controls_for, samples, totals
from scripts.fire_watch_timed import OFFLINE, private


def stationary(a, b):
    """Require subpixel agreement over much of the native image, away from overlays."""
    if a.shape != b.shape or np.array_equal(a,b):
        return False,0,0
    h,w = a.shape
    mask = np.zeros_like(a)
    mask[h//6:-h//6,w//8:-w//8] = 255
    points = cv2.goodFeaturesToTrack(a,320,.005,12,mask=mask)
    if points is None or len(points)<48:
        return False,0,0
    forward, found, _ = cv2.calcOpticalFlowPyrLK(a,b,points,None)
    backward, returned, _ = cv2.calcOpticalFlowPyrLK(b,a,forward,None)
    error = np.linalg.norm((backward-points).reshape(-1,2),axis=1)
    movement = np.linalg.norm((forward-points).reshape(-1,2),axis=1)
    quiet = ((found*returned).flatten()>0) & (error<1) & (movement<=1)
    x,y = points.reshape(-1,2)[quiet].T
    cols,rows = np.floor(x/w*4),np.floor(y/h*3)
    cells = set(zip(rows,cols))
    stable = quiet.mean()>=.7 and len(cells)>=6 and len(set(cols))>=3
    return bool(stable),int(quiet.sum()),len(points)


def compare(clock, out, scores):
    stats = defaultdict(Counter)
    data = []
    for job in controls_for(clock):
        key = job[0]
        name = 'ptz-'+key
        packet = verified_json(out/(name+'.json'),scores['files'][name])
        check(packet['plan']==scores['plan'] and packet['tag']==name,'Mismatched source')
        prev = None
        for sample,result in zip(samples(('ptz',*job)),packet['rows'],strict=True):
            i,t,raw,edge = sample
            check((i,t,edge,digest(raw))==(result['i'],result['ms'],result['edge'],result['sha']),
                  'Wrong exposure')
            image = _decode(raw)
            view = CameraView(None,**landmarks(image),details=())
            grey = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            if prev and edge and result['gap']<=2000 and result['previous'] and prev[0]['previous']:
                earlier,other,original,prior = prev
                check(t-earlier['ms']==result['gap'] and i==earlier['i']+1,'Wrong pair')
                same = same_background(view,other)
                terrain = estimate(prepare(image),prepare(original)) is not None
                motion,n,m = stationary(prior,grey)
                eligible = bool(motion and same and terrain)
                confirmed = result['clear'] and earlier['clear']
                data.append([key,i,edge,same,terrain,motion,n,m,confirmed])
                # The optical-flow check was prompted by four pairs from camera 07.
                # All ten recordings have been seen. Neither group is a holdout.
                for group in [edge,edge+('-known' if key=='project07' else '-rest')]:
                    stats[group].update(dict(compared=1,full=confirmed,baseline=same,
                        terrain_pair=same and terrain,alternative=eligible,
                        increment=eligible and not confirmed,disagree=confirmed and not motion))
            prev = (result,view,image,grey)
    return data,stats


def main(clock, out, pin, target):
    cv2.setNumThreads(1)
    private(target)
    scores = verified_json(out/'report.json',pin)
    check(all(scores[k] is False for k in OFFLINE),'Not a development replay')
    plan = verified_json(out/'plan.json',scores['plan'])
    names = {g+'-'+key for g,key in plan['jobs']}
    check(len(names)==len(plan['jobs']) and names==set(scores['files']) and
          all(Path(s).name==s for s in names),'Unexpected clips')
    summary = totals(out,scores['files'])
    rows,groups = compare(clock,out,scores)
    publish(target/'alignment.json',dict(script=digest(Path(__file__).read_bytes()),scores=pin,
            frames=summary,groups=groups,pairs=rows,opencv=cv2.__version__,**OFFLINE))
    print(len(rows),'pairs',summary['distinct_images'],'distinct images')


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3],Path(sys.argv[4]))
