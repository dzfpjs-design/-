"""Offline twofold crop verification of a locked temporal proposal. CPU inference only."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import argparse
import json
import math
import os
from pathlib import Path

from generic_agents.smoke_sequence import _box
from scripts import fire_crop_localization as legacy, fire_feature_maps as maps
from scripts import fire_single_crop as crop
from scripts.fire_onset import require, serialize, fingerprint
from scripts.fire_onset_rank import iou


AUDIT = '6b7e245a077d4c82ce79083d2482d631235bf0310ae87fe7eef3842d94364463'
FROZEN = '279eae5414a03a22159ed93c99cd18da677a78503c558583467ccb467f6176fa'
LIMIT = -0.7169448303222656
BATCH = 25


def screens(folder):
    """Read the same sealed outputs as fire_feature_audit.screens, without loading torch."""
    files = json.loads(maps.checked(folder/'frozen.json', FROZEN))
    plan = json.loads(maps.checked(folder/'plan.json', files['plan']))
    require(plan['limits']['temporal'] == LIMIT and set(files['files']) == set(legacy.SOURCES) | {'valid'},
            'Unexpected calibration or input source')
    batches = {}
    for part, pin in files['files'].items():
        body = json.loads(maps.checked(folder/(part+'.json'), pin))
        require(body['plan'] == files['plan'], 'Different prediction plan')
        batch = {item['key']: item for item in body['rows']}
        require(len(batch) == len(body['rows']), 'Repeated exposure')
        if part != 'valid':
            batches[part] = batch
    return batches


def lead(item):
    if item['output'] is None:
        return None
    value = item['output']['temporal']
    require(math.isfinite(value['score']), 'Non-finite temporal score')
    return value['spread'] if value['score'] >= LIMIT else None


def permitted(box, base):
    location = _box(box)
    if base or not location:
        return False
    x, y, u, v = location
    return (u-x)*(v-y) <= .06 and max(u-x, v-y) <= .5


def proposals(root, folder):
    # Only identity, positions and original dual detections are used here.
    # Frame digests are also checked when a completed checkpoint is reused.
    batches = screens(folder/'replay')
    frames, jobs = [], []
    seen = set()
    for part, (base, _, results, _) in legacy.SOURCES.items():
        originals = legacy.read(root, results)
        if isinstance(originals, dict):
            originals = originals.get('rows') or originals['records']
        src = (root/base).resolve()
        for row, old in zip(maps.manifest(root, part), originals, strict=True):
            key = row['digest']
            require(key == old['key'] and key not in seen and old.get('stamp', row['stamp']) == row['stamp']
                    and old.get('group', row['group']) == row['group'], 'Misaligned original decisions')
            seen.add(key)
            sample = dict(file=row['file'], sha256=key)
            crop._read(src, sample)
            item = batches[part].pop(key)
            box = lead(item)
            allowed = permitted(box, old['dual'])
            frames.append(dict(part=part, key=key, stamp=row['stamp'], group=row['group'],
                               base=old['dual'], temporal=box, called=allowed))
            if allowed:
                jobs.append((src, sample, box))
        require(not batches[part], 'Unmatched temporal prediction')
    return frames, jobs


def checkpoint(path, stamp, jobs, pool):
    if not path.is_file():
        payload = dict(plan=stamp, rows=list(pool.map(crop.infer, jobs)))
        maps.seal(path, dict(payload=payload, integrity=fingerprint(serialize(payload))))
    body = json.loads(path.read_bytes())
    saved = body['payload']
    require(saved['plan'] == stamp and fingerprint(serialize(saved)) == body['integrity']
            and [r['key'] for r in saved['rows']] == [sample['sha256'] for _, sample, _ in jobs],
            'Wrong or corrupted zoom batch')
    for row in saved['rows']:
        require(0 <= row['score'] <= 1 and (row['box'] is None or _box(row['box'])), 'Bad zoom response')
    return saved['rows']


def infer(root, folder, dest, workers):
    import cv2
    import onnxruntime
    from scripts import fire_lens_detect as cpu
    require(1 <= workers <= 5, 'At most five CPU processes')
    frames, jobs = proposals(root, folder)
    protocol = dict(frozen=FROZEN, limit=LIMIT, benchmark=fingerprint(serialize(frames)),
                    code=[fingerprint(Path(name).read_bytes()) for name in
                          (__file__, crop.__file__, cpu.__file__, maps.__file__, legacy.__file__)],
                    weights=[crop.PRIMARY, crop.SECONDARY], opencv=cv2.__version__,
                    onnxruntime=onnxruntime.__version__,
                    proposals=[dict(key=s['sha256'], box=b) for _, s, b in jobs])
    stamp = maps.seal(dest/'plan.json', protocol)
    print('plan', stamp, 'frames', len(frames), 'calls', len(jobs), flush=True)
    outputs = []
    with ProcessPoolExecutor(max_workers=workers, initializer=cpu.init) as pool:
        for start in range(0, len(jobs), BATCH):
            outputs.extend(checkpoint(dest/f'batch-{start:04}.json', stamp, jobs[start:start+BATCH], pool))
            print(len(outputs), '/', len(jobs), flush=True)
    by_key = {o['key']: o for o in outputs}
    for row in frames:
        result = by_key.get(row['key'])
        row['response'] = result
        row['added'] = bool(result and crop.accepted(row['temporal'], result))
        row['reported'] = row['base'] or (result['box'] if row['added'] else None)
    digest = maps.seal(dest/'frozen.json', dict(plan=stamp, rows=frames))
    print('sealed', digest, flush=True)
    return digest


def measure(rows):
    totals = legacy.assess(rows)
    early = [r for r in rows if r['truth'] and 0 <= r['seconds'] <= 60]
    weak = {r['group'] for r in early if r['weak']}
    hit = totals['early_seconds']
    before = set(totals['prior_groups'])
    strict = {g for g, t in hit.items() if t < 60}
    good = [r for r in early if r['reported'] and max(iou(r['reported'], b) for b in r['truth']) >= .5]
    require(set(hit) == {r['group'] for r in good}, 'Inconsistent onset scores')
    fields = ('views', 'hits', 'early_views', 'early_hits', 'early_no_prior', 'early_seconds',
              'pre', 'prior', 'daily', 'daily_hints', 'spans', 'new_spans', 'hit_frames')
    return dict({k: totals[k] for k in fields}, weak=len(weak), weak_hits=len(weak & set(hit)),
                weak_strict=len(strict & weak), weak_no_prior=len((weak & set(hit))-before),
                weak_strict_no_prior=len((strict & weak)-before), strict=len(strict),
                strict_no_prior=len(strict-before), early_frames=len(early), localized=len(good),
                extra=len(totals['added']))


def assess(folder, dest, pin):
    # This is the first access to the annotation ledger.
    frozen = json.loads(maps.checked(dest/'frozen.json', pin))
    archive = json.loads(maps.checked(folder/'audit.json', AUDIT))
    require(archive['ledger'] == FROZEN, 'Different source ledger')
    labeled = {r['key']: r for r in archive['rows']}
    require(len(labeled) == len(archive['rows']), 'Duplicate label')
    rows = []
    for result in frozen['rows']:
        reference = labeled.pop(result['key'])
        require(all(reference[k] == result[k] for k in ('base', 'group', 'part', 'stamp', 'temporal')),
                'Changed source score')
        rows.append(dict(reference, **result))
    require(not labeled, 'Missing observations')
    base = measure([dict(r, reported=r['base']) for r in rows])
    direct = measure([dict(r, reported=r['base'] or r['temporal']) for r in rows])
    verified = measure(rows)
    require(verified['weak'] == 22 and verified['early_views'] == 28, 'Reference groups changed')
    daily = {}
    for part in ('watch', 'clear'):
        day = [r for r in rows if r['part'] == part]
        daily[part] = dict(frames=len(day), calls=sum(r['called'] for r in day),
                           added=sum(r['added'] for r in day), reported=sum(bool(r['reported']) for r in day),
                           spans=len(legacy.episodes(day)))
    calls = [r for r in rows if r['called']]
    positives = [r for r in calls if r['truth'] and 0 <= r['seconds'] <= 60]
    stats = dict(total=len(calls), parts=dict(Counter(r['part'] for r in calls)),
                 categories=dict(Counter(r['kind'] for r in calls)), early=len(positives),
                 weak_early=sum(r['weak'] for r in positives),
                 weak_groups=len({r['group'] for r in positives if r['weak']}),
                 passed=sum(r['added'] for r in rows))
    report = dict(audit=AUDIT, predictions=pin, calls=stats, base=base, direct=direct,
                  verified=verified, continuous=daily)
    print('summary', maps.seal(dest/'summary.json', report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--workers', type=int, default=5)
    params = parser.parse_args()
    root = params.root.resolve()
    folder = root/'时序特征定位'
    dest = root/'特征放大'
    pin = infer(root, folder, dest, params.workers)
    assess(folder, dest, pin)


if __name__ == '__main__':
    os.umask(0o077)
    main()

