"""Prepare matched retrospective onset exposures separately from dense inference."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse

import cv2
import numpy as np

from scripts import fire_rise_inputs as inputs, fire_rise_joint as joint
from scripts.fire_onset import fingerprint, lock, require, serialize
from scripts.fire_plume_inputs import file_sha, partition


def paired(sequence):
    """One earlier, distinct control from the same camera for each annotated exposure."""
    targets = [row for row in sequence if 0 <= row['seconds'] <= 60 and row['truth']]
    pool = [r for r in sequence if -780 <= r['seconds'] <= -420 and r['kind'] == 'pre_onset']
    for target in targets:
        require(pool, 'Missing same-scene control')
        ref = min(pool, key=lambda x: (abs(x['stamp'] - target['stamp'] + 600), x['stamp']))
        pool.remove(ref)
        require(420 <= target['stamp'] - ref['stamp'] <= 840 and
                ref['group'] == target['group'] and ref['site'] == target['site'], 'Control mismatch')
        yield target, ref


def delta(src, seq, k):
    past = inputs.history(seq, k)
    if not past:
        return 'history', None
    frame = inputs.foreground(inputs.decode(src, seq[k]), [inputs.decode(src, seq[j]) for j in past])
    if frame is None:
        return 'unstable', None
    # Per-pixel median over three aligned signed brightness differences.
    planes = frame[:, :, 3:6]
    change = np.sort(planes, axis=2)[:, :, 1]
    success, buf = cv2.imencode('.png', change)
    require(success, 'Residual encoding failed')
    return 'ok', buf.tobytes()


def prepare(root, dest, part, workers):
    src, rows = inputs.source(root, part)
    if part in ('train', 'valid'):
        group = {r['digest']:dict(seconds=r['t'], truth=[r['box']] if r.get('box') else [],
                                  kind='pre_onset' if r['t'] < -1 and not r.get('box') else 'other')
                 for r in rows}
    else:
        classified, _ = joint.judge(root, root/'首烟动态定位', part, None)
        group = {r['key']: r for r in classified}
    jobs, truth = [], []
    for seq in partition(rows):
        matching = [dict(r, **{k: group[r['digest']][k] for k in ('seconds', 'truth', 'kind')}) for r in seq]
        by_id = {r['digest']: k for k, r in enumerate(seq)}
        for pos, neg in paired(matching):
            for r in (pos, neg):
                k = by_id[r['digest']]
                jobs.append((seq, k))
                truth.append(dict(part=part, key=r['digest'], group=r['group'], site=r['site'],
                                  pair=pos['digest'], seconds=r['seconds'], boxes=r['truth']))

    def one(job):
        seq, k = job
        r = seq[k]
        path = (src/r['file']).resolve()
        require(path.is_relative_to(root) and file_sha(path) == r['digest'], 'Invalid original')
        reason, payload = delta(src, seq, k)
        if payload:
            name = dest/'delta'/(r['digest']+'.png')
            if name.exists():
                require(name.read_bytes() == payload, 'Different historical delta')
            else:
                tmp = name.with_suffix('.partial')
                tmp.write_bytes(payload)
                tmp.replace(name)
        return dict(key=r['digest'], size=r['size'], file=str(path.relative_to(root)),
                    status=reason, change=fingerprint(payload) if payload else None,
                    refs=[seq[j]['digest'] for j in inputs.history(seq, k)])
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(one, jobs)), truth


def run(root, dest, dev, workers):
    cv2.setNumThreads(1)
    (dest/'delta').mkdir(exist_ok=True, parents=True, mode=0o700)
    samples, labels = [], []
    for part in (('train','valid') if dev else ('timeline','fresh','extra')):
        jobs, known = prepare(root, dest, part, workers)
        samples.extend(jobs)
        labels.extend(known)
    require(len(samples) == len({r['key'] for r in samples}), 'Exposure reused')
    lock(dest/'labels.json', labels)
    lock(dest/'inputs.json', sorted(samples, key=lambda x: x['key']))
    spec = dict(files={x:file_sha(dest/(x+'.json')) for x in ('labels','inputs')},
                count=len(samples), development=dev, code=file_sha(Path(__file__)))
    lock(dest/'inventory.json', spec)
    print(len(samples), spec['files']['inputs'], fingerprint(serialize(spec)))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('dest', type=Path)
    p.add_argument('--dev', action='store_true')
    p.add_argument('--workers', type=int, default=6)
    opts = p.parse_args()
    run(opts.root.resolve(), opts.dest, opts.dev, opts.workers)
