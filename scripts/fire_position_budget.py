"""Offline comparison of one extra review location per eligible development photo.

All policies preserve existing alarm boxes and use exactly the same photos.
The two model heads and overlapping crops are not independent observations.
No weights, live evidence, notification state or held-out footage are used.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from generic_agents.fire_watch_focus import auxiliary, compact
from generic_agents.smoke_regions import confirmed, distinct, local
from generic_agents.smoke_sequence import _aligned, _box, _unit


INDEX = '3cb21fb4ee38e502305152bf754a6c30aee827786792f7ec55d993d8e814d7e3'
POLICY = 'c2db748b9a04479c7550d2c91b1b582d41c749a90669ba566c8d81965a311247'
SIZES = dict(archive=462, stress=80, vn=72)
METHODS = ('highest', 'dual_first', 'supported', 'fused')
ORACLES = ('oracle_raw', 'oracle_with_fusion')


def require(ok, why):
    if not ok:
        raise ValueError(why)


def existing(result):
    """Reproduce small same-photo display geometry, without assuming live consent."""
    lead = compact(result['box'])
    if not (result['alarm'] and result['category'] == 'alert' and lead
            and lead == compact(result['follow_up_box']) and result['visibility'] == 'detail'
            and not result['signal_missing'] and not result['view_changed']
            and result['observation_issue'] not in ('stale', 'frozen', 'low_detail')):
        return []
    score = result['smoke_probability']
    require(_unit(score) and score >= .5, 'Invalid alarm score')
    shown = [dict(box=lead, score=score), *confirmed(lead, score, .5, result['other_primary'])]
    other = auxiliary(result['secondary_score'], result['secondary_box'], .5)
    if other and all(distinct(item['box'], other) for item in shown):
        shown.append(dict(box=other, score=result['secondary_score']))
    return shown


def available(box, shown):
    return local(box) and all(distinct(item['box'], box) for item in shown)


def proposals(crops, shown):
    """Four rounded 60% crops in row order. Head 3 is never a voter."""
    require(len(crops) == 4 and all(len(crop) == 3 for crop in crops), 'Incomplete crops')
    pool = []
    for tile, heads in enumerate(crops):
        for head, (score, box) in enumerate(heads):
            require(_unit(score) and (box is None or _box(box)), 'Invalid detection')
            if head == 2 or box is None or score < .5 or not available(box, shown):
                continue
            # Penalize only internal crop seams within 1% of the full frame.
            x, y, u, v = box
            edge = (x <= .41 if tile % 2 else u >= .59) or (y <= .41 if tile >= 2 else v >= .59)
            pool.append(dict(score=score, box=box, tile=tile, head=head, edge=edge))
    return pool


def choose(pool, shown):
    """Rank direct neighbours of each seed. Do not join a chain of drifting boxes."""
    if not pool:
        return {}
    peak = max(pool, key=lambda p: p['score'])
    ranking, dual = [], []
    for seed in pool:
        votes = [p for p in pool if _aligned(seed['box'], p['box'], .5)]
        if any(p['tile'] == seed['tile'] and p['head'] != seed['head'] for p in votes):
            dual.append(seed)
        key = (len({p['tile'] for p in votes}), len({p['head'] for p in votes}),
               not seed['edge'], seed['score'])
        ranking.append((key, seed, votes))
    _, best, votes = max(ranking, key=lambda item: item[0])
    # Fusion cannot move a candidate onto a displayed region or expand it past
    # the original area limit. Keep its seed score, not a new confidence.
    weights = [v['score'] * (.5 if v['edge'] else 1.) for v in votes]
    fused = [sum(v['box'][i]*w for v, w in zip(votes, weights)) / sum(weights) for i in range(4)]
    use = len(votes) > 1 and available(fused, shown) and _aligned(best['box'], fused, .5)
    return dict(highest=peak, dual_first=max(dual, key=lambda p: p['score'], default=peak),
                supported=best, fused=dict(best, box=fused) if use else best)


def freeze(root, replay):
    from scripts import fire_position_comparison as pc
    folder = replay / 'local'
    pins = pc.read(folder / 'index.json', INDEX)
    frozen, photos = {}, set()
    for part, size in SIZES.items():
        records = pc.read(folder / (part+'.json'), pins[part])
        require(len(records) == size, 'Incomplete development set')
        stream = pc.ordered(root, part, pc.REFERENCE[part])
        for row, (meta, views, jpeg) in zip(records, stream, strict=True):
            ref = row['input']
            key = meta['id']
            require(row['policy'] == POLICY and ref['source'] == part and ref['id'] == key
                    and ref['group'] == meta['group'] and ref['stamp'] == meta.get('stamp', meta.get('frame'))
                    and ref['sha'] == pc.digest(jpeg) and key not in frozen and ref['sha'] not in photos,
                    'Different policy, repeated photo or mismatched input')
            photos.add(ref['sha'])
            shown = existing(row['result'])
            pool = proposals(views[1:], shown)
            frozen[key] = dict(meta=meta, part=part, base=shown, pool=pool, picks=choose(pool, shown))
    return frozen


def repeats(entries):
    """Track direct overlap with both first and previous, allowing 300s between views."""
    tracks = defaultdict(list)
    count = hits = 0
    for group, stamp, box, added in sorted(entries):
        active = [(first, prior, at) for first, prior, at in tracks[group] if stamp-at <= 300]
        for i, (first, prior, at) in enumerate(active):
            if stamp > at and _aligned(box, prior, .5) and _aligned(box, first, .5):
                count += 1
                hits += added
                active.pop(i)
                break
        else:
            first = box
        tracks[group] = [(first, box, stamp), *active]
    return dict(repeat_300s=count, repeat_hits=hits)


def score(frozen, frames, masks, scope, match, compare):
    require(scope in ('alarm', 'every'), 'Unknown budget')
    stats = defaultdict(lambda: defaultdict(Counter))
    entries = defaultdict(list)
    for key, row in frozen.items():
        part, meta, base = row['part'], row['meta'], row['base']
        pool = row['pool'] if scope == 'every' or base else []
        picks = row['picks'] if pool else {}
        require(not pool or set(picks) == set(METHODS), 'Inconsistent review budget')
        truth = frames[key]['boxes'] if part == 'archive' else []
        groups = [part, 'multi'] if len(truth) > 1 else [part]
        methods = METHODS + ORACLES if truth else METHODS
        before = len(match(truth, base)) if truth else 0
        for group in groups:
            stats[group]['base'].update(photos=1, shown=bool(base), boxes=len(base))
            if truth:
                stats[group]['base'].update(annotations=len(truth), hits=before, complete=before == len(truth))
        gains = {label: len(match(truth, [*base, p])) - before
                 for label, p in picks.items()} if truth else {}
        if truth and pool:
            # Upper bounds are computed only after freezing all executable policies.
            for label, candidates in (('oracle_raw', pool), ('oracle_with_fusion', [*pool, picks['fused']])):
                gains[label] = max(len(match(truth, [*base, p])) for p in candidates) - before
        for method in methods:
            extra = picks.get(method)
            added = gains.get(method, 0)
            for group in groups:
                count = stats[group][method]
                count.update(extra=len(pool) > 0, newly_opened=bool(pool and not base))
                if truth:
                    count.update(hits=before + added, added=added, unmatched_extra=int(bool(pool))-added,
                                 gained=added > gains.get('highest', 0), lost=added < gains.get('highest', 0),
                                 complete=before + added == len(truth))
            if extra and part == 'archive':
                entries[method].append((meta['group'], meta['stamp'], extra['box'], added))
            if part == 'vn':
                layer, status = masks[key]
                count = stats['vn'][method]
                if status == 'valid':
                    chosen = base + ([extra] if extra else [])
                    centered = [compare(layer, item['box'])['centered'] for item in chosen]
                    count.update(valid=1, frames_hit=any(centered), off_center=len(chosen)-sum(centered))
                else:
                    count.update(unscored=1)
    for method in METHODS:
        stats['archive'][method].update(repeats(entries[method]))
    return stats


def run(root, replay):
    from scripts import fire_position_comparison as pc, fire_track_score as track, fire_vn_source as vn
    frozen = freeze(root, replay)
    fingerprint = sha256(json.dumps(frozen, sort_keys=True, allow_nan=False).encode()).hexdigest()
    frames, _, _ = track.load(root)
    require(set(frames) == {k for k, row in frozen.items() if row['part'] == 'archive'},
            'Annotation set changed')
    for key, frame in frames.items():
        require(all(frame[name] == frozen[key]['meta'][name] for name in ('group', 'stamp')),
                'Annotation clock mismatch')
    masks = {}
    for key, raw in vn.masks(root, pc.VN_SOURCE):
        require(key not in masks and frozen[key]['part'] == 'vn', 'Mismatched mask')
        meta = frozen[key]['meta']
        masks[key] = pc.thai.annotation(raw, (meta['width'], meta['height']))
    require(len(masks) == SIZES['vn'], 'Missing masks')
    return dict(policy=POLICY, proposals_sha256=fingerprint, script_sha256=pc.digest(Path(__file__).read_bytes()),
                **{mode: score(frozen, frames, masks, mode, track.match, pc.au.compare)
                   for mode in ('alarm', 'every')})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('replay', type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.replay), sort_keys=True, allow_nan=False))
