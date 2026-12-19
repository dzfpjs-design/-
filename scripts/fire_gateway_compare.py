"""Describe matched gains and losses. No threshold search or cross-clip pooling."""
import argparse
from math import ceil
from pathlib import Path
from statistics import median

from scripts.fire_bench import save
from scripts.fire_gateway_detail import PROFILES
from scripts.fire_prior_cues import checked, require


def delta(base, tested):
    return dict(count=len(tested), gained=len(tested-base), lost=len(base-tested))


def compare(rows, *, grouped):
    unit = 'group' if grouped else 'key'
    checks = dict(alarm=lambda r: r['alarm'], cue=lambda r: r['cue'], weak=lambda r: r['weak'],
                  any_hint=lambda r: r['alarm'] or r['weak'])
    if rows and all(x['cohort'] == 'marked' for x in rows):
        checks.update(located=lambda r: r['located'], alarm_at_smoke=lambda r: r['alarm'] and r['box'],
                      best_box=lambda r: r['box'] or r['second_box'])
    results = dict(photos=len(rows), units=len({r[unit] for r in rows}))
    for mode in PROFILES:
        stats = {}
        for key, fn in checks.items():
            def hits(name):
                return {r[unit] for r in rows if fn(r[name])}
            stats[key] = delta(hits('normal'), hits(mode))
        results[mode] = stats
    return results


def selective(rows):
    # Re-score only where today's weak frame already provides a usable cue.
    # Nothing can cancel a baseline decision or move the review rectangle.
    selected = [r for r in rows if r['normal']['weak'] and r['normal']['cue']
                and not r['normal']['alarm']]
    over = [r for r in selected if r['larger']['alarm']]
    return dict(eligible=len(selected), additional_bytes=sum(r['larger']['size'] for r in selected),
                crossed=len(over), matched=sum(r['larger']['box'] for r in over)
                if all(r['cohort'] == 'marked' for r in rows) else None)


def costs(rows, mode, timed=True):
    items = [r[mode] for r in rows]
    def distribution(field):
        values = sorted(r[field] for r in items)
        return dict(median=round(median(values), 2), p95=round(values[ceil(len(values)*.95)-1], 2))
    result = dict(fallback=sum(r['fallback'] for r in items), bytes=sum(r['size'] for r in items),
                  size=distribution('size'))
    if timed:
        result.update(encoding_ms=distribution('encode_ms'), scoring_ms=distribution('model_ms'))
    return result


def photos(folder, pin, *, reference=None):
    source = checked(folder/'index.json', pin)
    method = checked(folder/'method.json', source['method'])
    if reference is not None:
        from scripts.fire_gateway_keyframes import OPTIONS
        require(method['options'] == OPTIONS and source['engine']['av'] == '16.1.0')
        require(all(method[k] == reference[k] for k in ('source', 'labels', 'keys', 'provider')))
    else:
        require('options' not in method)
    rows = []
    for name, digest in sorted(source['blocks'].items()):
        require(Path(name).name == name)
        batch = checked(folder/name, digest)
        require(batch['method'] == source['method'])
        if reference is not None:
            require(batch['engine'] == source['engine'])
        rows.extend(batch['rows'])
    require([r['key'] for r in rows] == method['keys'] and len(set(method['keys'])) == len(rows) == 1124)
    marked = [r for r in rows if r['cohort'] == 'marked']
    controls = [r for r in rows if r['cohort'] != 'marked']
    require(len(marked) == 450)
    early = [r for r in marked if 0 <= r['t'] < 60]
    return dict(early=compare(early, grouped=True),
                inclusive=compare([r for r in marked if 0 <= r['t'] <= 60], grouped=True),
                marked=compare(marked, grouped=False), other=compare(controls, grouped=False),
                sources={key:compare([r for r in controls if r['cohort']==key], grouped=False)
                         for key in sorted({r['cohort'] for r in controls})},
                selective=dict(early=selective(early), marked=selective(marked), other=selective(controls)),
                costs={mode:costs(rows, mode, reference is None) for mode in PROFILES})


def clips(folder, pin):
    from scripts.fire_gateway_clips import CLIPS
    source = checked(folder/'clips.json', pin)
    results = {}
    for name, count, fps, digest in CLIPS:
        key = Path(name).stem
        record = checked(folder/(key+'.json'), source[key])
        require(record['fps'] == fps and record['digest'] == digest)
        results[key] = {}
        for mode in ('normal','quality'):
            groups = [g[mode] for g in record['groups']]
            rows = [r for group in groups for r in group]
            require([r['i'] for r in rows] == list(range(0, count, ceil(fps/4))))
            require(all(len(g) == 5 for g in groups[:-1]) and 1 <= len(groups[-1]) <= 5)
            first = next((r['i'] for r in rows if r['alarm']), None)
            results[key][mode] = dict(frames=len(rows), alarm=sum(r['alarm'] for r in rows),
                    first_index=first, first_seconds=round(first/fps, 3) if first is not None else None,
                    groups=sum(any(r['alarm'] for r in g) for g in groups),
                    weak=sum(r['category']=='weak' for r in rows), bytes=sum(r['size'] for r in rows))
    return results


def all_controls(root, base, pin, output):
    """Expand only the still-image comparison using the existing first-pass scores."""
    from collections import Counter, defaultdict
    from io import BytesIO
    from PIL import Image
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_watch_focus import auxiliary, review_cue
    from scripts.fire_bench import PRIMARY, SECONDARY, _read
    from scripts.fire_gateway_detail import inspect, render, selection
    from scripts.fire_feature_maps import seal

    ref = checked(base/'index.json', pin)
    method = checked(base/'method.json', ref['method'])
    provider, _ = selection(root, method['source'], method['labels'])
    folder = root/'连续视频/网关逐帧复核/stills'
    sealed = checked(folder/'sealed.json', method['source'])
    plan = checked(folder/'plan.json', sealed['plan'])
    source = {r['key']:r for name, digest in sealed['parts'].items()
              for r in checked(folder/name, digest)['rows']}
    targets = {r['key']:r for r in checked(root/'告警时刻复核/frames.json', method['labels'])}
    prior = {r['key']:r for name, digest in ref['blocks'].items()
             for r in checked(base/name, digest)['rows']}
    detector = load_detector(provider)
    require([detector.primary.digest, detector.secondary.digest] == [PRIMARY, SECONDARY])
    counts, candidates = Counter(), defaultdict(list)
    for filename, key in plan['images']:
        target = targets.get(key)
        if target and target['kind'] != 'pre_onset':
            continue
        cohort = 'before' if target else Path(filename).parts[0]
        counts[cohort] += 1
        r = source[key]
        p, s = r['primary'], r['secondary']
        cue = auxiliary(s, r['secondary_box'], .5) or review_cue(dict(smoke_probability=p,
                  secondary_score=s, box=r['box'], secondary_box=r['secondary_box'], threshold=.5))
        if p >= .5 or not cue:
            if key in prior:
                require(not (prior[key]['normal']['weak'] and prior[key]['normal']['cue']))
            continue
        if key in prior:
            item = prior[key]
        else:
            with Image.open(BytesIO(_read(root, dict(file=filename, sha256=key)))) as image:
                require(0 < image.width*image.height <= 16_000_000)
                source_image = image.convert('RGB')
            normal = inspect(detector, render(source_image, 'normal')[0], target or {})
            require(normal['digest'] == r['jpeg'] and abs(normal['primary']-p) < .0001
                    and abs(normal['secondary']-s) < .0001)
            if not normal['weak'] or not normal['cue']:
                continue
            raw, fallback = render(source_image, 'larger')
            item = dict(key=key, cohort=cohort, normal=normal,
                        larger=dict(inspect(detector, raw, target or {}), fallback=fallback))
        if item['normal']['weak'] and item['normal']['cue']:
            candidates[cohort].append({k:item[k] for k in ('key','cohort','normal','larger')})
    require(sum(counts.values()) == 12130 and counts['before'] == 1332)
    details = dict(reference=pin, counts=counts, candidates=candidates)
    return dict(digest=seal(output, details),
                groups={k:dict(total=n, **selective(candidates[k])) for k,n in counts.items()})


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('folder', type=Path)
    ap.add_argument('--photos', required=True)
    ap.add_argument('--clips', required=True)
    ap.add_argument('--keys')
    ap.add_argument('--controls', type=Path)
    args = ap.parse_args()
    report = dict(photos=photos(args.folder/'photos', args.photos),
                  clips=clips(args.folder/'clips', args.clips), source=[args.photos, args.clips])
    if args.keys:
        index = checked(args.folder/'photos/index.json', args.photos)
        reference = checked(args.folder/'photos/method.json', index['method'])
        report.update(keyframes=photos(args.folder/'keys', args.keys, reference=reference))
        report['source'].append(args.keys)
    if args.controls:
        report['controls'] = all_controls(args.controls, args.folder/'photos', args.photos,
                                          args.folder/'controls.json')
    save(args.folder/'comparison.json', report)
