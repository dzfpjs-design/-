"""Separate timed responses without geometry, labelled locations, and operator exposure."""
import argparse
from collections import defaultdict
from pathlib import Path

from scripts import fire_rise_predict as scan, fire_focus_eval as focus
from scripts.fire_onset import require, lock, read, serialize, fingerprint
from scripts.fire_plume_results import assess, archive_forecast, old, join

SIGNALS = ('alarm', 'secondary', 'third', 'temporal', 'original', 'rise', 'combined')


def verify_series(root, dest, part):
    base = dest/part
    plan = read(base/'plan.json')
    src, inputs = scan.frames(root, part, plan['input_sha'])
    require(plan['part'] == part and plan['inputs'] == scan.data.identity(inputs)
            and plan['recipe'] == read(dest/'train/model.json')
            and plan['inference'] == scan.data.plume.file_sha(Path(scan.__file__)), 'Wrong frozen reference')
    rows = scan.read_packet(base/'prediction.json', fingerprint(serialize(plan)))
    scan.validate(src, inputs, rows)
    for r in rows:
        best = r['candidates'][0] if r['candidates'] else None
        require(bool(best) == (r['status'] == 'ok') and r['rise'] == (
            best['box'] if best and best['score'] >= plan['recipe']['cutoff'] else None), 'Prediction edited')
    return rows


def comparison(root, dest, part):
    rows = verify_series(root, dest, part)
    prior = root/'微弱烟羽定位'
    frozen = root/'烟羽局部复核/locked'
    if part == 'timeline':
        base = old(root, prior)
    elif part == 'fresh':
        base = archive_forecast(root, prior)
    else:
        base = focus.reference(frozen, part, getattr(focus, part.upper()))
    current = focus.attach([dict(r, local=r['rise']) for r in rows], base)
    for item, ref in zip(current, base, strict=True):
        item['extended'] = ref['dual'] or item['rise']
        if part == 'timeline':
            item.update(truth=ref['truth'], seconds=ref['seconds'], kind=ref['kind'])
        if part in ('watch', 'clear'):
            item.update(alarm=ref['alarm'], review=ref['review'], original=bool(ref['alarm'] or ref['review']),
                        combined=bool(ref['alarm'] or ref['review'] or item['rise']))
    if part in ('fresh', 'extra'):
        folder, checksum = (('新增序列/hpwren', focus.LABELS) if part == 'fresh'
                             else ('首分钟补标/extra', focus.TRUTH))
        current = join(current, read(root/folder/'truth/labels.json', checksum))
    return current


def timed(rows, method):
    days = defaultdict(list)
    for r in rows:
        days[r['event']].append(r)
    early, anytime, clean, before, frames, clocks = 0, 0, 0, 0, 0, []
    for group in days.values():
        prior = [r for r in group if r['kind'] == 'pre_onset' and r[method]]
        hits = [r['seconds'] for r in group if 0 <= r['seconds'] <= 300 and r[method]]
        early += int(bool(hits) and min(hits) <= 60)
        anytime += int(bool(hits))
        clean += int(bool(hits) and min(hits) <= 60 and not prior)
        before += int(bool(prior))
        frames += len(prior)
        if hits:
            clocks.append(min(hits))
    return dict(dates=len(days), first_minute=early, first_five=anytime, no_prior_early=clean,
                prior_days=before, prior_frames=frames, pre=sum(r['kind']=='pre_onset' for r in rows),
                first_response=sorted(clocks))


def unseen(root, dest, lock_sha):
    base = root/'独立首烟'
    pin = read(base/'lock.json', lock_sha)
    records = verify_series(root, dest, 'unseen')
    reference = dest/'reference'
    plan = read(reference/'spec.json')
    require(plan['source'] == pin['files']['inputs.json'] == read(dest/'unseen/plan.json')['input_sha'],
            'Holdout streams differ')
    ref = scan.read_packet(reference/'frozen.json', fingerprint(serialize(plan)))
    for r, v in zip(records, ref, strict=True):
        require(r['key'] == v['key'], 'Wrong reference key')
        r.update(alarm=v['alarm'], secondary=bool(v['secondary']), third=bool(v['third']),
                 temporal=v['temporal'], original=bool(v['alert_or_review'] or v['alarm']),
                 combined=bool(v['alert_or_review'] or v['alarm'] or r['rise']),
                 dual=v['dual'], scores=v['scores'])
    # Never use timing-only labels as proof that the model found the fire.
    groups = read(base/'truth/groups.json', pin['files']['truth/groups.json'])
    rows = join(records, read(base/'truth/labels.json', pin['files']['truth/labels.json']))
    require({g['group'] for g in groups} == {r['group'] for r in rows}
            and len(groups) == len({r['event'] for r in rows}) == pin['dates'], 'Changed event split')
    report = {}
    for key, subset in [('all', groups), ('strict', [g for g in groups if g['strict']]),
                        ('unseen_view', [g for g in groups if not g['view_seen_training']])]:
        keys = {g['group'] for g in subset}
        stream = [r for r in rows if r['group'] in keys]
        report[key] = {method: timed(stream, method) for method in SIGNALS}
    return rows, report


def summarize(root, dest, part, lock_sha=None):
    if part == 'unseen':
        require(lock_sha, 'Pin independent archive')
        rows, report = unseen(root, dest, lock_sha)
    else:
        rows = comparison(root, dest, part)
        if part in ('watch', 'clear'):
            report = {m: dict(frames=sum(bool(r[m]) for r in rows), spans=len(focus.spans(rows, m)))
                      for m in ('alarm', 'original', 'rise', 'combined')}
        else:
            report = {m: assess(rows, m) for m in ('dual', 'rise', 'extended')}
    result = dict(report=report, source=lock_sha, rows_sha=fingerprint(serialize(rows)),
                  code=scan.data.plume.file_sha(Path(__file__)))
    lock(dest/part/'scores.json', result)
    return rows, report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('parts', nargs='+', choices=scan.PARTS)
    p.add_argument('--lock-sha')
    args = p.parse_args()
    for part in args.parts:
        _, report = summarize(args.root, args.out, part, args.lock_sha)
        if part == 'unseen':
            print(part, {k: [v[x] for x in ('first_minute', 'first_five', 'prior_frames')] for k, v in report['all'].items()})
        elif part in ('watch','clear'):
            print(part, report)
        else:
            print(part, {k: [v[x] for x in ('early_hit', 'hit', 'first_without_prior', 'prior')] for k, v in report.items()})
