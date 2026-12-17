"""One crop per image, offline. Only restore missing full-frame boxes at frozen lead scores."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path

from scripts import fire_single_crop as crop
from scripts.fire_bench import PRIMARY, SECONDARY, _read
from scripts.fire_state_archive import save

RULE = 'adb1287cf02a3c9643194fcd5270318ff69fe990fcf49dccca0c9bca128a1c1b'
SOURCES = {
    'timeline': ('样本库', '烟羽专用训练/history/timeline.json', '烟羽专用训练/history/test.baseline.json', '烟羽专用训练/history/timeline.json'),
    'fresh':('新增序列/hpwren', '新增序列/hpwren/inputs.json', '微弱烟羽定位/reference/detectors.json', '新增序列/hpwren/truth/labels.json'),
    'extra':('首分钟补标/extra', '首分钟补标/extra/inputs.json', '烟羽局部复核/locked/extra/comparison/reference.json', '首分钟补标/extra/truth/labels.json'),
    'clear':('连续值守对照/20261204', '连续值守对照/20261204/inputs.json', '烟羽局部复核/locked/clear/comparison/reference.json', None),
    'watch':('连续值守对照', '连续值守对照/inputs.json', '烟羽局部复核/locked/watch/comparison/reference.json', None),
}
PINS = {
    '烟羽专用训练/history/timeline.json': '30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc',
    '烟羽专用训练/history/test.baseline.json': '9745f505672c30080dbe2866d6e0afaba05ca8e7d3bee75dbca3d1b18bfaa28d',
    '新增序列/hpwren/inputs.json': 'b7d05f674809fe5093ebd7f7c7be0a432b1ba42e08f9205255838b1aec3f36c1',
    '微弱烟羽定位/reference/detectors.json': '27013c38dbe7756726eb39d3c8d6e4fe29a76f3b00b554686351b22898b142d3',
    '新增序列/hpwren/truth/labels.json': 'f1368af75dd7e948be3ea207768fb425836c05711041079c1e3c53aabe99079c',
    '首分钟补标/extra/inputs.json': 'c4c1a92c5a75c804896a6859565e2219aa5e08cd41a54d0ba0917a8c767d8a1a',
    '烟羽局部复核/locked/extra/comparison/reference.json': '351d83824080f070b19c63d5a12e8b9fd8a1cd426c2fe7480fe736de641e7e27',
    '首分钟补标/extra/truth/labels.json': '207705066e39e6c302e1f621b0c394a27c2b8860cc45a7c1da9c9f2ebba7060d',
    '连续值守对照/20261204/inputs.json': '6e279f8fbb1541066cf05d38b78481e8bfe094ad219f1b758efea2fcbf3f955d',
    '烟羽局部复核/locked/clear/comparison/reference.json': '67634c304f7d3fa09fea31123f6b965cee116e663dbebd9fd1e76f539b0d0f75',
    '连续值守对照/inputs.json': '5310c37c99875d0875478797ff27e0fc5f7f1f0473a369c7e48151306e78ff1f',
    '烟羽局部复核/locked/watch/comparison/reference.json': '86837e892e49c0b8b9e3299cd67d81da258ef763fb80a6e2b239a589b0d317fb',
}


def read(root, name):
    raw = (root / name).read_bytes()
    if sha256(raw).hexdigest() != PINS[name]:
        raise ValueError('Changed archive ' + name)
    return json.loads(raw)


def prediction(part, old):
    if part == 'timeline':
        a, b, first, second = old['score'], None, old['primary'], None
    elif part == 'fresh':
        a, b = old['scores'][:2]
        first, second = old['primary'], old['secondary']
    else:
        a, b, first, second = old['primary'], old['secondary'], None, None
    return dict(primary_or_review=bool(old['dual']), yolo11n=a, yolov8s=b, box=first, second_box=second)


def candidate(raw):
    return not raw['primary_or_review'] and (
        raw['yolo11n'] >= .2 or (raw['yolov8s'] is not None and raw['yolov8s'] >= .5))


def complete(raw, restore):
    """Restore only eligible missing raw boxes. Never replace a saved score."""
    result = dict(recovered=[], lead=None, mismatch=False)
    if not candidate(raw):
        return result
    local = dict(raw)
    for role, key, box, cutoff in [('primary', 'yolo11n', 'box', .2),
                                   ('secondary', 'yolov8s', 'second_box', .5)]:
        expected = raw[key]
        if expected is None or expected < cutoff:
            continue
        if local[box] is None:
            score, location = restore(role)
            result['recovered'].append(dict(role=role, observed=score, expected=expected, box=location))
            if score != expected:
                result['mismatch'] = True
                return result
            local[box] = location
        lead = crop.propose(local)
        if lead is not None:
            result['lead'] = lead
            break
    return result


def worker(job):
    from generic_agents.smoke_detector import _decode
    from scripts.fire_lens_detect import pair

    root, sample, raw = job
    image = None

    def restore(role):
        nonlocal image
        if image is None:
            image = _decode(_read(root, sample))
        return getattr(pair, role)(image)

    result = complete(raw, restore)
    response = crop.infer((root, sample, result['lead'])) if result['lead'] else None
    return dict(key=sample['sha256'], response=response, **result)


def exposures(root):
    frames, jobs, keys = [], [], set()
    for part, (src, images, results, _) in SOURCES.items():
        folder = (root / src).resolve()
        records = read(root, results)
        if isinstance(records, dict):
            records = records.get('rows') or records['records']
        for sample, old in zip(read(root, images), records, strict=True):
            key = sample['digest']
            if (key in keys or key != old['key'] or old.get('stamp', sample['stamp']) != sample['stamp']
                    or old.get('group', sample['group']) != sample['group']):
                raise ValueError('Different archive frame or duplicate')
            keys.add(key)
            image = dict(sha256=key, file=sample['file'])
            _read(folder, image)
            raw = prediction(part, old)
            frames.append(dict(key=key, group=sample['group'], stamp=sample['stamp'], part=part,
                               base=old['dual'], secondary_known=raw['yolov8s'] is not None))
            if candidate(raw):
                jobs.append((folder, image, raw))
    return frames, jobs


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def recover(output, plan, jobs, workers):
    from scripts.fire_lens_detect import init
    results = {}
    with ProcessPoolExecutor(max_workers=workers, initializer=init) as pool:
        for i in range(0, len(jobs), 24):
            path = output / f'batch-{i:04d}.json'
            batch = jobs[i:i+24]
            if not path.exists():
                entries = list(pool.map(worker, batch))
                save(path, dict(plan=plan, entries=entries, sha=digest(entries)))
                print('restored', i + len(batch), flush=True)
            block = json.loads(path.read_bytes())
            entries = block['entries']
            if (block['plan'] != plan or digest(entries) != block['sha']
                    or [d['key'] for d in entries] != [s['sha256'] for _, s, _ in batch]):
                raise ValueError('Checkpoint identity mismatch')
            results.update((d['key'], d) for d in entries)
    return results


def run(root, workers):
    import cv2
    import onnxruntime
    from scripts import fire_lens_detect
    from generic_agents import smoke_detector, smoke_sequence

    if not 1 <= workers <= 3 or sha256(Path(crop.__file__).read_bytes()).hexdigest() != RULE:
        raise ValueError('Changed crop policy or CPU budget')
    output = root / '事故核对/单次放大定位'
    frames, jobs = exposures(root)
    code = {Path(p).name: sha256(Path(p).read_bytes()).hexdigest() for p in
            (fire_lens_detect.__file__, smoke_detector.__file__, smoke_sequence.__file__)}
    plan = save(output / 'plan.json', dict(source=PINS, rules=RULE, code=code,
        weights=[PRIMARY, SECONDARY], cv=cv2.__version__, ort=onnxruntime.__version__,
        pipeline=sha256(Path(__file__).read_bytes().split(b'\n# METRICS\n')[0]).hexdigest(),
        score_equality='exact', unavailable_secondary='do_not_infer', iou=.5,
        early=[0, 60], gap_seconds=300, max_crops=1,
        jobs=[(sample['sha256'], raw) for _, sample, raw in jobs]))
    print('plan', plan, len(frames), len(jobs), flush=True)
    results = recover(output, plan, jobs, workers)
    ledger = save(output / 'predictions.json', dict(plan=plan, rows=results))
    print('ledger', ledger, flush=True)
    evaluate(root, output, frames, results, ledger)


# METRICS
def extra_references(root, keys):
    from scripts.fire_bench import encode
    archive = {}
    for name in ('blind-v1', 'localize-holdout'):
        trial = root / '盲测' / name
        protocol = json.loads((trial / 'protocol.json').read_bytes())
        snapshots = json.loads((trial / 'results.json').read_bytes())
        if (not snapshots['complete'] or protocol['weights'][:2] != [PRIMARY, SECONDARY]
                or snapshots['protocol_sha256'] != sha256(encode(protocol)).hexdigest()):
            raise ValueError('Unexpected secondary model archive')
        for signature in snapshots['events'].values():
            packet = json.loads((trial / 'events' / (signature + '.json')).read_bytes())
            integrity = packet.pop('integrity')
            if packet['signature'] != signature or sha256(encode(packet)).hexdigest() != integrity:
                raise ValueError('Secondary archive changed')
            for score in packet['scores']:
                key = score['sha256']
                if key in keys:
                    if key in archive:
                        raise ValueError('Duplicate reference')
                    archive[key] = dict(score=score['yolov8s'], box=score['second_box'])
    if len(archive) != 56:
        raise ValueError('Different reference set')
    return archive


def full(job):
    from generic_agents.smoke_detector import _decode
    from scripts.fire_lens_detect import pair
    root, sample = job
    score, box = pair.secondary(_decode(_read(root, sample)))
    return dict(key=sample['sha256'], score=score, box=box)


def supplemental_frames(frames, old):
    return [r['key'] for r in frames if r['part'] == 'timeline' and not r['base']
            and not old.get(r['key'], {}).get('lead')
            and not old.get(r['key'], {}).get('mismatch')]


def supplemental_crop(job):
    root, image, lead = job
    return crop.infer((root, image, lead))


def packets(folder, plan, pool, jobs, operation):
    saved = {}
    for start in range(0, len(jobs), 32):
        path = folder / f'{start:05d}.json'
        batch = jobs[start:start+32]
        if not path.exists():
            rows = list(pool.map(operation, batch))
            save(path, dict(plan=plan, rows=rows, sha=digest(rows)))
            print(operation.__name__, start + len(rows), flush=True)
        block = json.loads(path.read_bytes())
        rows = block['rows']
        if (block['plan'] != plan or digest(rows) != block['sha']
                or [r['key'] for r in rows] != [j[1]['sha256'] for j in batch]):
            raise ValueError('Unusable extra checkpoint')
        saved.update((r['key'], r) for r in rows)
    return saved


def supplement(root, output, frames, old, ledger, workers):
    from generic_agents import fire_compute
    from generic_agents.smoke_detector import _decode
    from scripts.fire_lens_detect import init
    folder = root / '样本库'
    src = read(root, SOURCES['timeline'][1])
    images = {r['digest']: dict(file=r['file'], sha256=r['digest']) for r in src}
    archived = extra_references(root, images)
    candidate_keys = [f['key'] for f in frames if f['part'] == 'timeline' and not f['base']]
    check = sorted(k for k in candidate_keys if k in archived and k not in old)[:8]
    if len(check) != 8:
        raise ValueError('Not enough held reference frames')
    restore = [k for k in candidate_keys if old.get(k, {}).get('mismatch')]
    plan = save(output / 'supplement.json', dict(ledger=ledger, archive=digest(archived),
        original_provider='coreml', restore_primary=restore, compare='exact', secondary='cpu',
        check=check, candidates=candidate_keys, rules=RULE, models=[PRIMARY, SECONDARY],
        runtime=sha256(Path(fire_compute.__file__).read_bytes()).hexdigest(),
        code=sha256(Path(__file__).read_bytes().split(b'\n# SCORE\n')[0]).hexdigest()))
    print('supplement', plan, flush=True)
    repaired = output / 'coreml.json'
    if not repaired.exists():
        engine = fire_compute.load_detector('coreml')
        if (engine.primary.digest, engine.secondary.digest) != (PRIMARY, SECONDARY):
            raise ValueError('Core ML weights changed')
        scores = {}
        for k in restore:
            score, box = engine.primary(_decode(_read(folder, images[k])))
            scores[k] = dict(score=score, box=box)
        del engine
        save(repaired, dict(plan=plan, rows=scores, sha=digest(scores)))
    cache = json.loads(repaired.read_bytes())
    if (cache['plan'] != plan or set(cache['rows']) != set(restore) or
            cache['sha'] != digest(cache['rows'])):
        raise ValueError('Wrong Core ML recovery')
    corrected = dict(old)
    for k, row in cache['rows'].items():
        raw = dict(primary_or_review=False, yolo11n=old[k]['recovered'][0]['expected'],
                   box=None, yolov8s=None, second_box=None)
        corrected[k] = dict(key=k, response=None,
            **complete(raw, lambda role: (row['score'], row['box'])))
    with ProcessPoolExecutor(max_workers=workers, initializer=init) as pool:
        tested = packets(output / 'calibration', plan, pool, [(folder, images[k]) for k in check], full)
        for k in check:
            if tested[k] != dict(key=k, **archived[k]):
                raise ValueError('Secondary calibration differs')
        missing = supplemental_frames(frames, corrected)
        computed = packets(output / 'missing', plan, pool,
                           [(folder, images[k]) for k in missing if k not in archived], full)
        expanded = dict(corrected)
        for k in missing:
            row = archived[k] if k in archived else computed[k]
            raw = dict(primary_or_review=False, yolo11n=0., box=None, yolov8s=row['score'], second_box=row['box'])
            expanded[k] = dict(key=k, lead=crop.propose(raw), response=None, mismatch=False,
                               source='archived' if k in archived else 'computed')
        jobs = [(folder, images[k], expanded[k]['lead']) for k in candidate_keys
                if expanded.get(k, {}).get('lead') and not old.get(k, {}).get('response')]
        extras = packets(output / 'crops', plan, pool, jobs, supplemental_crop)
        for k, answer in extras.items():
            expanded[k] = dict(expanded[k], response=answer)
            if k in corrected and corrected[k]['lead']:
                corrected[k] = expanded[k]
    stats = dict(check=len(check), coreml=len(restore), differing=sum(corrected[k]['mismatch'] for k in restore),
                 archived=len(missing)-len(computed), computed=len(computed), crops=len(extras))
    print('supplemented', stats, flush=True)
    extra_pin = save(output / 'extended.json', dict(plan=plan, computed=digest(computed),
        counts=stats, rows={k: expanded[k] for k in candidate_keys if k in expanded}))
    return corrected, expanded, extra_pin


# SCORE
EXPECTED_LEDGERS = {
    'strict': 'b3cae64d19d703e7afd53dd03230a22803cb8f4c7e067518d0dd14705a59e8e6',
    'expanded': '38807902da80a86c0779b8843e011816119592802aeda9c32e6e87c31a642e8c',
}


def semantic_pin(results):
    # Timing is machine-dependent and never participates in the policy.
    entries = {}
    for k, row in results.items():
        response = row['response']
        stable = {f: response[f] for f in ('key', 'score', 'box')} if response else None
        entries[k] = dict(row, response=stable)
    return digest(entries)


def decision(frame, results):
    evidence = results.get(frame['key'])
    if frame['base'] or not evidence or evidence['mismatch']:
        return frame['base']
    response = evidence['response']
    if response is not None:
        if response['key'] != frame['key'] or not evidence['lead']:
            raise ValueError('Wrong projected crop')
        if crop.accepted(evidence['lead'], response):
            return response['box']
    return None


def episodes(rows):
    last = {}
    spans = []
    for r in sorted(rows, key=lambda item: (item['group'], item['stamp'])):
        if not r['reported']:
            continue
        group, t = r['group'], r['stamp']
        if group not in last or t - last[group]['end'] > 300:
            last[group] = dict(group=group, start=t, end=t, frames=0, had_base=False)
            spans.append(last[group])
        span = last[group]
        span.update(end=t, frames=span['frames'] + 1, had_base=span['had_base'] or bool(r['base']))
    return spans


def assess(rows):
    from scripts.fire_onset_rank import iou
    positive = [r for r in rows if r['truth']]
    early = [r for r in positive if 0 <= r['seconds'] <= 60]
    pre = [r for r in rows if r['kind'] == 'pre_onset']
    prior = [r for r in pre if r['reported']]
    hit = [r for r in positive if r['reported'] and
           max(iou(box, r['reported']) for box in r['truth']) >= .5]
    first = {}
    for r in hit:
        first[r['group']] = min(r['seconds'], first.get(r['group'], r['seconds']))
    early_hit = {k: t for k, t in first.items() if 0 <= t <= 60}
    had_prior = {r['group'] for r in prior}
    days = [r for r in rows if r['kind'] == 'continuous']
    spans = episodes(days)
    return dict(annotated=len(positive), views=len({r['group'] for r in positive}),
        early_frames=len(early), early_views=len({r['group'] for r in early}),
        hits=len(first), hit_frames=len(hit), early_hits=len(early_hit),
        early_no_prior=len(early_hit.keys() - had_prior), early_seconds=early_hit,
        locations=first, prior_groups=sorted(had_prior), prior=len(prior), pre=len(pre),
        daily=len(days), daily_hints=sum(bool(r['reported']) for r in days), spans=len(spans),
        new_spans=sum(not s['had_base'] for s in spans), episodes=spans,
        added=[r['key'] for r in rows if r['reported'] and not r['base']])


def labeled(root, frames):
    labels = {p: {r['digest']: r for r in read(root, spec[-1])}
              for p, spec in SOURCES.items() if spec[-1]}
    result = []
    for r in frames:
        part = r['part']
        if part not in labels:
            result.append(dict(r, truth=[], seconds=None, kind='continuous'))
            continue
        item = labels[part].pop(r['key'])
        status = item['box_status']
        boxes = []
        if status in ('annotated', 'multiple'):
            boxes = item.get('boxes') or [item['box']]
            if item['t'] < 0 or not all(boxes):
                raise ValueError('Invalid positive')
        elif status == 'pre_onset' and item['t'] >= 0:
            raise ValueError('Unexpected pre-onset exposure')
        result.append(dict(r, truth=boxes, seconds=item['t'], kind=status))
    if any(labels.values()):
        raise ValueError('Missing prediction')
    return result


def report(root, output, frames, ledger, cohorts, name):
    if any(semantic_pin(cohorts[k]) != expected for k, expected in EXPECTED_LEDGERS.items() if k in cohorts):
        raise ValueError('Unexpected archived predictions. Keep the changed run separate.')
    rows = labeled(root, frames)
    sections = {}
    for mode, known in cohorts.items():
        measurements = [dict(r, reported=decision(r, known)) for r in rows]
        sections[mode] = dict(all=assess(measurements),
            completed=sum(bool(d['response']) for d in known.values()),
            by_part={k: assess([r for r in measurements if r['part'] == k]) for k in SOURCES})
    baseline = sections['base']['all']
    names = ('views', 'early_views', 'annotated', 'early_frames', 'hits', 'hit_frames',
             'early_hits', 'early_no_prior', 'pre', 'prior', 'daily', 'daily_hints', 'spans')
    if tuple(baseline[n] for n in names) != (50, 28, 450, 49, 20, 70, 1, 1, 1332, 25, 2880, 53, 9):
        raise ValueError('Historical localization counts differ')
    for mode, section in sections.items():
        results = section['all']
        if not baseline['locations'].keys() <= results['locations'].keys():
            raise ValueError('Lost existing localization')
        results['new_early'] = sorted(results['early_seconds'].keys() - baseline['early_seconds'].keys())
        print(mode, section['completed'], *(results[k] for k in
              ('early_hits', 'early_no_prior', 'hits', 'prior', 'daily_hints', 'spans', 'new_spans')))
    print(name, save(output / name, dict(ledger=ledger, sections=sections)))


def early_proposals(rows, results):
    """Recheck frozen leads against labels after both rounds, without running a model."""
    early = [r for r in rows if r['truth'] and 0 <= r['seconds'] <= 60]
    groups = {r['group'] for r in early}
    candidates = []
    from scripts.fire_onset_rank import iou
    for r in early:
        d = results.get(r['key'])
        if d and d['response']:
            candidates.append(dict(key=r['key'], group=r['group'], seconds=r['seconds'],
                overlap=max(iou(box, d['lead']) for box in r['truth']),
                score=d['response']['score'], passed=crop.accepted(d['lead'], d['response'])))
    return dict(groups=len(groups), frames=len(early), proposals=candidates,
                forwarded=len({r['group'] for r in candidates}),
                overlap=len({r['group'] for r in candidates if r['overlap'] > 0}),
                matched=len({r['group'] for r in candidates if r['overlap'] >= .5}))


args = argparse.Namespace(supplement=False)


def evaluate(root, output, frames, results, ledger):
    report(root, output, frames, ledger, dict(base={}, strict=results), 'lower.json')
    if args.supplement:
        corrected, expanded, extra_pin = supplement(root, output, frames, results, ledger, args.workers)
        existing = {k for k, r in results.items() if r['response']}
        new = {r['key'] for path in (output / 'crops').glob('*.json')
               for r in json.loads(path.read_bytes())['rows']}
        if existing & new or existing | new != {k for k, r in expanded.items() if r['response']}:
            raise ValueError('Projected crop ledger is missing or duplicated')
        report(root, output, frames, extra_pin, dict(base={}, primary=corrected, expanded=expanded),
               'report.json')
        audit = early_proposals(labeled(root, frames), expanded)
        print('early', save(output / 'early.json', dict(ledger=extra_pin, **audit)))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--workers', type=int, default=3)
    parser.add_argument('--supplement', action='store_true')
    args = parser.parse_args()
    run(args.root.resolve(), args.workers)
