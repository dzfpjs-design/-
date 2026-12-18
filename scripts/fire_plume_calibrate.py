"""Development-only fit of the peak ranker and operating points. No external labels."""
import argparse
from pathlib import Path
import math
import os

import numpy as np

from scripts import fire_plume_extract as source
from scripts.fire_onset import require, read, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_plume_local import geometry

DEV = dict(train='45dd7c8a03243cfa4c8536907d1c3d0720fed898a75d623875e1bd9e6c2968ce',
           valid='9ea87189dcb96850b7429b25d2c1c087244213ed3cb70c4fbcf71f677e4d3c62',
           ridge='8f4c63c3fa528d5ee3b411d43313f4d9eb6db54d8084c1a2e2b807c5dfde7b25')
BRANCHES = ('peak','prominence','joint','forest')
LIMITS = dict(strict=0,review=1)
SCALES = (1.,math.sqrt(2.),2.)
SEED = 541732


def data(root,folder,part):
    require(part in DEV,'No evaluation data allowed in fitting')
    if part=='ridge':
        labels = {}
    else:
        tags = source.maps.clips.maps.manifest(root,part,True)
        selected = source.maps.motion.fit.prior.eligible(tags)
        labels = {r['digest']:r for r in tags if r['digest'] in selected}
    for row in source.load(folder,part,DEV[part]):
        key = row['key']
        if row['state']!='ok' or (part!='ridge' and key not in labels):
            continue
        item = labels.get(key,{})
        yield row['peaks'],item.get('box'),item.get('t')


def inside(box,truth):
    x,y,_,_ = geometry(box)
    return truth[0]<=x<=truth[2] and truth[1]<=y<=truth[3]


def fit(samples):
    from sklearn.ensemble import ExtraTreesClassifier
    # All development clips were also used by the underlying motion model.
    # This is a second-stage fit. Never use its resubstitution performance.
    X,y,weights = [],[],[]
    for peaks,truth,t in samples:
        if truth:
            candidates = [p for p in peaks if inside(p['box'],truth)]
            importance = 3. if t<=60 else 1.
        else:
            require(t is not None and t<0,'Unlabeled image is not a negative example')
            candidates = peaks
            importance = 1.
        for p in candidates:
            X.append(p['features'])
            y.append(int(bool(truth)))
            weights.append(importance/len(candidates))
    features = np.asarray(X,np.float32)
    require(np.isfinite(features).all() and set(y)=={0,1},'Incomplete training classes')
    model = ExtraTreesClassifier(n_estimators=96,max_depth=10,min_samples_leaf=6,
                                 max_features=.45,random_state=SEED,n_jobs=3)
    model.fit(features,y,sample_weight=weights)
    # Numeric-only model export. Loading a candidate never unpickles code.
    trees = []
    for item in model.estimators_:
        tree = item.tree_
        trees.append(dict(left=tree.children_left.tolist(),right=tree.children_right.tolist(),
                          feature=tree.feature.tolist(),cut=tree.threshold.tolist(),
                          probability=tree.value[:,0,1].tolist()))
    frozen = dict(positive=sum(y),negative=len(y)-sum(y),dimensions=features.shape[1],trees=trees)
    require(np.allclose(classify(frozen,features),model.predict_proba(features)[:,1],atol=1.e-9),
            'Candidate export mismatch')
    return frozen


def classify(model, X):
    if not len(X):
        return np.empty(0)
    X = np.asarray(X,np.float32)
    require(X.shape==(len(X),model['dimensions']) and np.isfinite(X).all(),'Invalid feature vector')
    index = np.arange(len(X))
    score = np.zeros(len(X))
    for tree in model['trees']:
        left,right,feature,cut,prob = [np.asarray(tree[k]) for k in
                                       ('left','right','feature','cut','probability')]
        node = np.zeros(len(X),int)
        for _ in range(10):
            column = feature[node]
            advance = column>=0
            if not advance.any():
                break
            child = np.where(X[index,np.maximum(column,0)]<=cut[node],left[node],right[node])
            node = np.where(advance,child,node)
        require((feature[node]<0).all(),'Unterminated tree path')
        score += prob[node]
    return score/len(model['trees'])


def rank(model, scenes):
    X = [p['features'] for peaks in scenes for p in peaks]
    values = iter(classify(model,X))
    for peaks in scenes:
        ranked = [dict(p,forest=float(next(values))) for p in peaks]
        yield {method:max(ranked,key=lambda r:r[method]) if ranked else None for method in BRANCHES}


def extent(box,scale):
    x,y,w,h = geometry(box)
    a,b = w*scale/2,h*scale/2
    return [max(0.,x-a),max(0.,y-b),min(1.,x+a),min(1.,y+b)]


def threshold(controls,unknown,allowed):
    require(min(len(controls),len(unknown))>allowed,'Insufficient calibration footage')
    return max(sorted(s,reverse=True)[allowed] for s in (controls,unknown))


def calibrate(model,samples):
    ranked = list(rank(model,[p for p,_,_ in samples]))
    choices = {}
    for method in BRANCHES:
        controls,unknown,marks = [],[],[]
        for peaks,(_,truth,t) in zip(ranked,samples,strict=True):
            top = peaks[method]
            if truth:
                marks.append((t,truth,top))
            elif top is not None:
                (unknown if t is None else controls).append(top[method])
        require(marks and all(t>=0 for t,_,_ in marks),'Missing calibration labels')
        for policy,n in LIMITS.items():
            cutoff = threshold(controls,unknown,n)
            fired = [(t,truth,p) for t,truth,p in marks if p and p[method]>cutoff]
            def quality(scale):
                overlaps = [(t,iou(extent(p['box'],scale),truth)) for t,truth,p in fired]
                return [sum(t<=60 and q>=.5 for t,q in overlaps),sum(q>=.5 for _,q in overlaps),
                        sum(q for _,q in overlaps)]
            scale = max(SCALES,key=quality)
            choices[method+'_'+policy] = dict(cutoff=cutoff,scale=scale,method=method,
                quality=quality(scale),positives=len(fired),early=sum(t<=60 for t,_,_ in marks),
                controls=len(controls),unknown=len(unknown),before=sum(s>cutoff for s in controls),
                background=sum(s>cutoff for s in unknown))
    return choices


def protocol(folder):
    return dict(code=fingerprint(Path(__file__).read_bytes()),dev=DEV,
                recipe=fingerprint((folder/'response/plan.json').read_bytes()),seed=SEED)


def run(root,folder):
    import sklearn
    maps = source.maps
    require(maps.plan(root,'mps')==read(folder/'response/plan.json'),'Different camera archive')
    model = fit(data(root,folder,'train'))
    model_pin = maps.clips.maps.seal(folder/'forest.json',model)
    samples = [s for part in ('valid','ridge') for s in data(root,folder,part)]
    settings = calibrate(model,samples)
    for name,trial in settings.items():
        print(name,round(trial['cutoff'],4),round(trial['scale'],3),trial['quality'][:2],
              trial['before'],trial['background'])
    print(maps.clips.maps.seal(folder/'calibration.json',
          dict(**protocol(folder),model=model_pin,sklearn=sklearn.__version__,settings=settings)))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    run(args.root.resolve(),args.folder)
