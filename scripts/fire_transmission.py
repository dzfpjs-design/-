"""Offline full-frame local transmission proposals. No YOLO score or label is an input."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import argparse
import os

import cv2
import numpy as np

from scripts import fire_plume_inputs as alignment
from scripts.fire_onset import fingerprint, lock, read, require, serialize


INVENTORY = {
    'dev': '4a97e0c8fa5cf733c1fed4e8cd32f8f7e5ebfaeef6a443ccaac924d30967f5a1',
    'replay': '1f7246c3ba4b0b2388ae812f9f39a99230312cd72a51f755003e1b0a0afa08a1',
}
HISTORIES = (
    ('样本库', '烟羽专用训练/history/train.json', '74bd084f815471db1e057b9235868ccd44e5b18f45a4c7ef14d5261bf11404b1'),
    ('样本库', '烟羽专用训练/history/valid.json', '4c664593ff66e00da711e11404379a02b1a41a70cbed661a6e49a4fe977b5142'),
    ('样本库', '烟羽专用训练/history/timeline.json', '30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc'),
    ('新增序列/hpwren', '新增序列/hpwren/inputs.json', 'b7d05f674809fe5093ebd7f7c7be0a432b1ba42e08f9205255838b1aec3f36c1'),
    ('首分钟补标/extra', '首分钟补标/extra/inputs.json', 'c4c1a92c5a75c804896a6859565e2219aa5e08cd41a54d0ba0917a8c767d8a1a'),
)
BASELINES = (
    ('烟羽专用训练/history/test.baseline.json', '9745f505672c30080dbe2866d6e0afaba05ca8e7d3bee75dbca3d1b18bfaa28d'),
    ('微弱烟羽定位/reference/detectors.json', '27013c38dbe7756726eb39d3c8d6e4fe29a76f3b00b554686351b22898b142d3'),
    ('烟羽局部复核/locked/extra/comparison/reference.json', '351d83824080f070b19c63d5a12e8b9fd8a1cd426c2fe7480fe736de641e7e27'),
)
EARLY = '278e39ae5a1efeb915ecb73d3d00ace06736f0ba3be75b34966eb73de7fbf0e0'
SCALES = ((12, 10), (20, 16), (36, 24), (60, 32))
W, H = 768, 512


def check_history(frame, previous):
    """References are already fixed by the versioned lens inventory."""
    require(len(previous) == 3 and len({r['digest'] for r in [frame, *previous]}) == 4, 'Repeated reference')
    for ref, (low, high) in zip(previous, ((20, 122), (123, 240), (241, 440))):
        require(all(ref[k] == frame[k] for k in ('group', 'site', 'size')) and
                low <= frame['stamp'] - ref['stamp'] <= high, 'Wrong view or reversed clock')


def observations(root, part):
    folder = root/'原始候选核查'/part
    inv = read(folder/'inventory.json', INVENTORY[part])
    rows = read(folder/'inputs.json', inv['files']['inputs'])
    lookup = {}
    for directory, source, pin in (HISTORIES[:2] if part == 'dev' else HISTORIES[2:]):
        for row in read(root/source, pin):
            # Some archival manifests also contain annotations. Strip at the boundary.
            f = {k: row[k] for k in ('digest', 'stamp', 'size', 'group', 'site')}
            f['file'] = directory + '/' + row['file']
            require(f['digest'] not in lookup, 'Duplicate source')
            lookup[f['digest']] = f
    for row in rows:
        current = lookup[row['key']]
        refs = [lookup[k] for k in row['refs']]
        require(current['file'] == row['file'] and current['size'] == row['size'], 'Image mismatch')
        check_history(current, refs)
    return rows, lookup


def decode(root, item):
    path = (root/item['file']).resolve()
    require(path.is_relative_to(root), 'Unexpected path')
    raw = path.read_bytes()
    require(fingerprint(raw) == item['digest'], 'Photograph changed')
    bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(bgr is not None and list(bgr.shape[1::-1]) == item['size'], 'Invalid image geometry')
    bgr = cv2.resize(bgr, (2*W, 2*H), interpolation=cv2.INTER_AREA)
    y = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (W, H), interpolation=cv2.INTER_AREA)
    small = cv2.resize(bgr, (W, H), interpolation=cv2.INTER_AREA)
    chroma = small[:, :, 0].astype(np.float32) - small[:, :, 2]
    return y, chroma


def moments(current, old):
    """Sufficient statistics for slope, offset, fit error and blue/red difference."""
    y, c = current
    b, d = old
    shift = alignment.translate(b, y)
    if shift is None:
        return None
    transform = np.float32([[1, 0, shift[0]], [0, 1, shift[1]]])
    b, d = cv2.split(cv2.warpAffine(cv2.merge([b.astype(np.float32), d]), transform,
                                    (W, H), borderMode=cv2.BORDER_REPLICATE))
    i = y.astype(np.float32)
    return cv2.merge([b, i, b*b, i*i, b*i, d, c])


def fit(stats):
    """Fit observed luminance I = t*B + b. Weak ridge shrinks flat patches toward t=1."""
    bg, cur, bb, ii, bi, old_c, new_c = np.moveaxis(stats, -1, 0)
    var = np.maximum(bb-bg*bg, 0)
    cov = bi-bg*cur
    t = (cov+1)/(var+1)
    err = np.sqrt(np.maximum(ii-cur*cur-2*t*cov+t*t*var, 0))
    return bg, cur, old_c, new_c, t, err, np.sqrt(var)


def evidence(center, ring):
    """Compare fitted transmission to its local surround, in either contrast direction."""
    x, y, c, d, gain, error, texture = fit(center)
    u, v, a, b, local, noise, surround = fit(ring)
    expected = v + local*(x-u)
    change = y-expected
    alpha = np.clip(1-gain/np.maximum(local, .1), 0, 1)
    # A neutral veil mixes the predicted scene with an intensity in [0,255].
    # Penalize solutions that imply impossible airlight or strong nonneutral color.
    impossible = np.maximum(0, np.abs(y-(1-alpha)*expected-127.5*alpha)-127.5*alpha)
    color = np.abs(d-(1-alpha)*(b+local*(c-a)))
    strength = (np.abs(change)+alpha*texture)/(2 + noise + .45*error + impossible + .5*color)
    score = strength * alpha/(.12+alpha)
    valid = ((local > .45) & (local < 1.55) & (texture >= 4) & (surround >= 4) &
             (gain > .02) & (alpha > .04) & (np.abs(change) >= 1.5))
    return np.where(valid, score, 0.), change, alpha


def iou(a, b):
    common = max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))
    total = sum((r[2]-r[0]) * (r[3]-r[1]) for r in (a, b))
    return common/(total-common) if common else 0.


def peaks(stats):
    """Full grid on longest baseline. Keep 20 separated windows before fine checks."""
    candidates = []
    for w, h in SCALES:
        small = cv2.blur(stats, (w, h))[::2, ::2]
        outer = cv2.blur(stats, (2*w, 2*h))[::2, ::2]
        score, _, _ = evidence(small, (4*outer-small)/3)
        score[:h//2+7] = score[-h//2-7:] = 0.
        score[:, :w//2+6] = score[:, -w//2-6:] = 0.
        best = (score > 0) & (cv2.dilate(score, np.ones((h//2*2+1, w//2*2+1), np.uint8)) == score)
        ys, xs = np.nonzero(best)
        order = np.argsort(-score[ys, xs], kind='stable')[:48]
        for k in order:
            x, y = int(xs[k])*2, int(ys[k])*2
            box = (x-w//2, y-h//2, x+w//2, y+h//2)
            candidates.append((float(score[y//2, x//2]), box))
    windows = []
    for _, box in sorted(candidates, key=lambda p: -p[0]):
        if not any(iou(box, seen) >= .25 for seen in windows):
            windows.append(box)
        if len(windows) == 20:
            break
    return windows


def local(stats, boxes):
    centers, rings = [], []
    for l, t, r, b in boxes:
        dx, dy = (r-l)//2, (b-t)//2
        block = stats[t:b, l:r].mean(axis=(0, 1), dtype=np.float64)
        outer = stats[t-dy:b+dy, l-dx:r+dx].mean(axis=(0, 1), dtype=np.float64)
        centers.append(block)
        rings.append((4*outer-block)/3)
    return evidence(np.asarray(centers), np.asarray(rings))


def rank(boxes, checks):
    """Require consistent brightening or darkening on at least two past comparisons."""
    scores, signs, alphas = [np.array(series) for series in zip(*checks)]
    reliable = np.where(signs*signs[-1] > 0, scores, 0.)
    weight = np.sqrt(scores[-1] * np.minimum(np.median(reliable, axis=0), scores[-1]))
    selected = []
    for k in np.argsort(-weight, kind='stable')[:5]:
        if weight[k] <= 0:
            break
        l, t, r, b = boxes[k]
        selected.append(dict(box=[l/W, t/H, r/W, b/H], score=round(float(weight[k]), 7),
                             attenuation=alphas[:, k].round(5).tolist(),
                             delta=signs[:, k].round(5).tolist()))
    return selected


def scan(root, row, lookup):
    current = decode(root, lookup[row['key']])
    checks, boxes = [], []
    refs = [decode(root, lookup[k]) for k in row['refs']]
    for old in reversed(refs):
        field = moments(current, old)
        if field is None:
            return dict(key=row['key'], status='unstable', candidates=[])
        if not checks:
            boxes = peaks(field)
        checks.append(local(field, boxes) if boxes else None)
        del field
    return dict(key=row['key'], status='ok', candidates=rank(boxes, checks[::-1]) if boxes else [])


def predict(root, dest, part, rows, lookup, workers):
    folder = dest/part
    folder.mkdir(mode=0o700, exist_ok=True)
    scheme = dict(code=fingerprint(Path(__file__).read_bytes()),
                  align=fingerprint(Path(alignment.__file__).read_bytes()),
                  inventory=INVENTORY[part], numpy=np.__version__, opencv=cv2.__version__)
    lock(folder/'plan.json', scheme)
    pin = fingerprint(serialize(scheme))
    outputs = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(rows), 16):
            batch = rows[start:start+16]
            file = folder/f'batch-{start:04}.json'
            if not file.exists():
                values = list(pool.map(lambda row: scan(root, row, lookup), batch))
                job = dict(plan=pin, rows=values)
                lock(file, dict(job=job, integrity=fingerprint(serialize(job))))
            else:
                for row in batch:
                    for key in (row['key'], *row['refs']):
                        path = (root/lookup[key]['file']).resolve()
                        require(path.is_relative_to(root) and fingerprint(path.read_bytes()) == key, 'Changed original')
            sealed = read(file)
            job = sealed['job']
            require(fingerprint(serialize(job)) == sealed['integrity'] and job['plan'] == pin
                    and [r['key'] for r in job['rows']] == [r['key'] for r in batch], 'Damaged checkpoint')
            outputs.extend(job['rows'])
            print(part, len(outputs), '/', len(rows), flush=True)
    result = dict(plan=pin, rows=outputs)
    lock(folder/'predictions.json', result)
    return fingerprint(serialize(result))


def load_cases(root, dest, part, pin):
    # Open this split's labels only once the full list of predictions is sealed.
    predictions = read(dest/part/'predictions.json', pin)['rows']
    folder = root/'原始候选核查'/part
    inv = read(folder/'inventory.json', INVENTORY[part])
    labels = read(folder/'labels.json', inv['files']['labels'])
    lookup = {x['key']: x for x in labels}
    require(len(lookup) == len(predictions) == len(labels)
            and set(lookup) == {p['key'] for p in predictions}, 'Invalid image join')
    result = []
    for p in predictions:
        case = lookup[p['key']]
        target = lookup[case['pair']]
        require(target['group'] == case['group'] and target['boxes'] and
                (0 <= case['seconds'] <= 60 if case['boxes'] else -780 <= case['seconds'] <= -420),
                'Wrong onset or counterexample')
        result.append(dict(**p, **{k: v for k, v in case.items() if k != 'key'}))
    return result


def date_fold(group):
    return int(fingerprint(group[:8].encode())[:12], 16) % 5


def top(row):
    return row['candidates'][0]['score'] if row['candidates'] else 0.


def calibrate(rows):
    # Same held-out dates and maximum-control rule as FIRE_LENS.
    held = [r for r in rows if date_fold(r['group']) == 0]
    controls = [top(x) for x in held if not x['boxes']]
    require(controls and max(controls) > 0, 'No calibration controls')
    return dict(dates=sorted({r['group'][:8] for r in held}), controls=len(controls),
                cutoff=round(max(controls) + .0001, 7))


def prior(root, rows):
    original = {}
    for name, checksum in BASELINES:
        values = read(root/name, checksum)
        if isinstance(values, dict):
            values = values.get('rows') or values['records']
        for item in values:
            require(item['key'] not in original, 'Repeated original detection')
            original[item['key']] = bool(item['dual'])
    early = read(root/'事故核对/单次放大定位/early.json', EARLY)
    proposals = {item['key']: item['group'] for item in early['proposals']}
    targets = {r['key']: r['group'] for r in rows if r['boxes']}
    require(len(proposals) == 7 and all(targets[k] == g for k, g in proposals.items()),
            'Changed single-crop population')
    touched = {g for k, g in targets.items() if original[k] or k in proposals}
    missing = set(targets.values()) - touched
    require(len(targets) == 49 and len(missing) == 22, 'Changed reference cohort')
    return original, missing


def evaluate(rows, cutoff):
    labels = [r for r in rows if r['boxes']]
    controls = [r for r in rows if not r['boxes']]
    groups = {r['group'] for r in labels}
    require(groups == {r['group'] for r in controls} and len(labels) == len(controls) and
            {r['key'] for r in labels} == {r['pair'] for r in controls}, 'Unpaired evaluation')
    report = dict(groups=len(groups), pairs=len(labels),
                  unaligned=sum(r['status'] != 'ok' for r in rows))
    for name, n, minimum in [('top1', 1, 0.), ('top5', 5, 0.), ('review', 1, cutoff)]:
        hits, centered, proposed, early = set(), set(), set(), set()
        before = 0
        for row in rows:
            for c in row['candidates'][:n]:
                if c['score'] < minimum:
                    continue
                group = row['group']
                if not row['boxes']:
                    before += 1
                    early.add(group)
                    break
                proposed.add(group)
                x, y, u, v = c['box']
                for box in row['boxes']:
                    if iou(c['box'], box) >= .5:
                        hits.add(group)
                    if x <= (box[0]+box[2])/2 <= u and y <= (box[1]+box[3])/2 <= v:
                        centered.add(group)
        report[name] = dict(proposed=len(proposed), hits=len(hits), centered=len(centered),
                            hit_without_control=len(hits-early), control_frames=before,
                            control_groups=len(early), hit_groups=sorted(hits))
    return report


def run(root, workers):
    require(workers in (1, 2, 3), 'Use one to three CPU workers')
    cv2.ocl.setUseOpenCL(False)
    cv2.setNumThreads(1)
    dest = root/'透过率定位'
    dest.mkdir(mode=0o700, exist_ok=True)
    dev, book = observations(root, 'dev')
    trial, sources = observations(root, 'replay')
    def ids(items):
        return {k for row in items for k in (row['key'], *row['refs'])}
    require(ids(dev).isdisjoint(ids(trial)) and
            {book[k]['group'][:8] for k in ids(dev)}.isdisjoint(
                {sources[k]['group'][:8] for k in ids(trial)}), 'Split overlaps')
    development = predict(root, dest, 'dev', dev, book, workers)
    known = load_cases(root, dest, 'dev', development)
    setting = calibrate(known)
    lock(dest/'locked.json', dict(development=development, **setting))
    replay = predict(root, dest, 'replay', trial, sources, workers)
    cases = load_cases(root, dest, 'replay', replay)
    original, missing = prior(root, cases)
    ledger = []
    for r in cases:
        tags = r['boxes']
        ledger.append(dict(key=r['key'], group=r['group'], seconds=r['seconds'],
                           status=r['status'], control=not bool(tags), original=original[r['key']],
                           missing=r['group'] in missing, reviewed=top(r) >= setting['cutoff'],
                           best_iou=[max((iou(c['box'], b) for b in tags), default=None)
                                     for c in r['candidates']]))
    lock(dest/'assessment.json', ledger)
    report = dict(development=development, replay=replay, assessment=fingerprint(serialize(ledger)),
                  cutoff=setting['cutoff'], missing_groups=sorted(missing))
    for label, rows in [('dev', known), ('all', cases), ('missed', [r for r in cases if r['group'] in missing])]:
        report[label] = evaluate(rows, setting['cutoff'])
        print(label, report[label]['groups'], report[label]['top1']['hits'],
              report[label]['top5']['hits'], report[label]['review']['hits'],
              report[label]['review']['control_frames'])
    lock(dest/'summary.json', report)
    print('summary', fingerprint(serialize(report)))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--workers', type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    run(args.root.resolve(), args.workers)

