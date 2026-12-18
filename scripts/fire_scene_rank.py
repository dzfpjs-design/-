"""Train on development views only. Store numeric trees, never executable checkpoints."""
from collections import Counter
import os
from pathlib import Path
import sys

import numpy as np

from scripts import fire_scene_archive as archive
from scripts import fire_native_fit as native
from scripts import fire_plume_calibrate as baseline
from scripts.fire_plume_extract import DETECTOR
from scripts.fire_onset import require, read, fingerprint
from scripts.fire_onset_rank import iou

SEED = 61304
DEV_SHA = '0f86b47429ecd4e92dec9e52f88ae9fd0875704c80bf421b7a40951cd8ddb4db'
METHODS = ('motion', 'joint')
LIMITS = {'strict': 0, 'primary': 1, 'wider': 5}


def association(center, boxes):
    """Current detector support near this peak only. No location or session identifiers."""
    x, y = center
    evidence = np.zeros(6)
    for confidence, (l, t, r, b) in boxes:
        w, h = r-l, b-t
        if w <= 0 or h <= 0:
            raise ValueError('Invalid detector box')
        d = max(abs(2*x-r-l)/w, abs(2*y-b-t)/h)
        if d <= 2.:
            small = max(w, h) < .15
            values = [confidence, confidence/(1+d), confidence if d <= 1 else 0,
                      1., 1/(1+d), confidence if small else 0]
            evidence = np.maximum(evidence, values)
    return evidence.tolist()


def frames(root, dest, parts, pin):
    files = root/'机位时序响应'/'detector'
    index = read(files/'index.json', DETECTOR)
    lookup = {}
    for part in parts:
        data = read(files/(part+'.json'), index['files'][part])
        require(data['part'] == part, 'Wrong detector partition')
        lookup[part] = {r['digest']: r for r in data['rows']}
        require(len(lookup[part]) == len(data['rows']), 'Duplicate proposal key')
    for part, item, result in archive.collect(root, dest, parts, pin):
        obs = lookup[part].pop(result['key'])
        require(obs['group'] == item['group'] and obs['stamp'] == item['stamp'],
                'Different camera exposure')
        peaks = result['peaks']
        for i, p in enumerate(peaks):
            p['features'].extend([p['features'][0]/peaks[0]['features'][0], float(i == 0)])
            p['joint'] = p['features'] + association(p['center'], obs['boxes'])
        yield part, item, peaks
    require(not any(lookup.values()), 'Unpaired detector records')


def development(root, dest):
    train, calibration = [], []
    rows = archive.clips.maps.manifest(root, 'train', True)
    zones = native.holdout(rows)
    labels = {}
    for part, items in [('train', rows), ('valid', archive.clips.maps.manifest(root, 'valid', True))]:
        allowed = native.fitting.prior.eligible(items)
        labels[part] = {r['digest']: r for r in items if r['digest'] in allowed}
    for part, item, peaks in frames(root, dest, archive.DEV, DEV_SHA):
        k = item['digest']
        if part == 'ridge':
            calibration.append((peaks, None, None))
            continue
        row = labels[part].get(k)
        if row is None:
            continue
        zone = zones[k] if part == 'train' else 'calibration'
        if zone == 'exclude':
            continue
        sample = (peaks, row['box'], row['t'])
        (train if zone == 'train' else calibration).append(sample)
    return train, calibration


def target(peak, box):
    l, t, r, b = box
    x, y = peak['center']
    return [(l+r-2*x)/(2*(r-l)), (b+t-2*y)/(2*(b-t)), np.log(r-l), np.log(b-t)]


def restore(center, offset):
    dx, dy, lw, lh = offset
    w, h = np.exp(lw), np.exp(lh)
    x, y = center[0]+dx*w, center[1]+dy*h
    return [float(c) for c in (max(0., x-w/2), max(0., y-h/2), min(1., x+w/2), min(1., y+h/2))]


def fit(train, field):
    from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor
    features, labels, weights, locations = [], [], [], []
    counts = Counter()
    for peaks, box, t in train:
        if box:
            # One vote per image. Do not treat unlabeled areas in fire frames as negatives.
            l, top, r, b = box
            nearest = [p for p in peaks if l <= p['center'][0] <= r and top <= p['center'][1] <= b]
            counts['annotated'] += 1
            if not nearest:
                continue
            counts['early' if t <= 60 else 'later'] += 1
            choice = nearest[0]
            features.append(choice[field])
            locations.append(target(choice, box))
            labels.append(1)
            weights.append(5. if t <= 60 else 1.)
        else:
            require(t < 0, 'Missing development label')
            counts['prior'] += 1
            for p in peaks:
                features.append(p[field])
                labels.append(0)
                weights.append(1/len(peaks))
    X, y, weight = np.asarray(features, np.float32), np.asarray(labels), np.asarray(weights)
    require(np.isfinite(X).all() and set(y) == {0, 1} and counts['early'], 'Missing development class')
    kwargs = dict(n_estimators=96, max_depth=10, max_features=.40, random_state=SEED, n_jobs=4)
    ranker = ExtraTreesClassifier(min_samples_leaf=6, **kwargs).fit(X, y, sample_weight=weight)
    where = y == 1
    localize = ExtraTreesRegressor(min_samples_leaf=4, **kwargs).fit(
        X[where], locations, sample_weight=weight[where])
    def encode(trees, classification):
        result = []
        for entry in trees.estimators_:
            tree = entry.tree_
            values = tree.value[:, 0, 1] if classification else tree.value[:, :, 0]
            result.append(dict(feature=tree.feature.tolist(), left=tree.children_left.tolist(),
                               right=tree.children_right.tolist(), cut=tree.threshold.tolist(),
                               probability=values.tolist()))
        return dict(dimensions=X.shape[1], trees=result)
    model = dict(field=field, detector=encode(ranker, True), location=encode(localize, False),
                 counts=counts, examples=len(labels))
    require(np.allclose(ranker.predict_proba(X)[:, 1], baseline.classify(model['detector'], X),
                        rtol=0, atol=1.e-10), 'Classifier export changed scores')
    require(np.allclose(localize.predict(X[where]), estimate(model['location'], X[where]),
                        rtol=0, atol=1.e-10), 'Location export changed coordinates')
    return model


def estimate(model, inputs):
    X = np.asarray(inputs, np.float32)
    require(X.shape == (len(X), model['dimensions']) and np.isfinite(X).all(), 'Bad input')
    index = np.arange(len(X))
    result = np.zeros((len(X), 4))
    for tree in model['trees']:
        left, right, feature, cut, loc = [np.asarray(tree[k]) for k in
                                          ('left', 'right', 'feature', 'cut', 'probability')]
        node = np.zeros(len(X), int)
        for _ in range(10):
            col = feature[node]
            child = np.where(X[index, np.maximum(col, 0)] <= cut[node], left[node], right[node])
            node = np.where(col >= 0, child, node)
        require((feature[node] < 0).all(), 'Unterminated geometry tree')
        result += loc[node]
    return result / len(model['trees'])


def predict(model, scenes):
    field = model['field']
    X = [p[field] for peaks in scenes for p in peaks]
    scores = baseline.classify(model['detector'], X)
    ranked = []
    start = 0
    selected = []
    for peaks in scenes:
        if not peaks:
            ranked.append(None)
            continue
        winner = int(np.argmax(scores[start:start+len(peaks)]))
        selected.append(X[start+winner])
        ranked.append(dict(score=float(scores[start+winner]), center=peaks[winner]['center']))
        start += len(peaks)
    if selected:
        for p, offset in zip((v for v in ranked if v), estimate(model['location'], selected), strict=True):
            p['box'] = restore(p['center'], offset)
    return ranked


def calibrate(model, samples):
    predictions = predict(model, [s[0] for s in samples])
    pairs = list(zip(samples, predictions, strict=True))
    controls = sorted([p['score'] for (_, box, _), p in pairs if not box and p], reverse=True)
    require(len(controls) > max(LIMITS.values()), 'Insufficient controls')
    result = dict(controls=sum(not s[1] for s in samples),
                  early=sum(bool(b) and t <= 60 for _, b, t in samples), thresholds={})
    for name, number in LIMITS.items():
        cutoff = controls[number]
        hits = [(box, t, p) for (_, box, t), p in pairs if p and p['score'] > cutoff]
        result['thresholds'][name] = dict(cutoff=cutoff, background=sum(not b for b, _, _ in hits),
            early=sum(bool(b) and t <= 60 and iou(p['box'], b) >= .5 for b, t, p in hits))
    return result


def protocol():
    return dict(source=DEV_SHA, detector=DETECTOR, limits=LIMITS, memory=archive.protocol(),
                scripts=[fingerprint(Path(m.__file__).read_bytes()) for m in
                         (sys.modules[__name__], baseline, native, native.fitting.prior)])


def run(root, dest):
    import sklearn
    train, check = development(root, dest)
    results = {}
    for method, field in zip(METHODS, ('features', 'joint'), strict=True):
        model = fit(train, field)
        results[method] = dict(pin=archive.seal(dest/(method+'.json'), model),
                               calibration=calibrate(model, check))
        print(method, dict(model['counts']), results[method]['calibration'], flush=True)
    print(archive.seal(dest/'model.json', dict(protocol=protocol(), models=results,
                                               sklearn=sklearn.__version__)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
