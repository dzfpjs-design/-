"""Read annotations only after sealing both arms. Never change the baseline queue."""
from collections import Counter
from pathlib import Path
import argparse
import os

from scripts import fire_motion_report as ref, fire_outline_predict as scoring
from scripts.fire_onset import require, read, fingerprint, serialize
from scripts.fire_outline_peaks import HOME, clips, seal, sha

ARMS = scoring.train.net.METHODS
DECISIONS = ('base', 'joint', *ARMS)
SOURCES = ('ordered', *ARMS)


def decision(base, estimate, cutoff):
    if base:
        return base
    if estimate and estimate['score'] > cutoff:
        return estimate['box']
    return None


def attach(row, new, cutoffs):
    require(new['key'] == row['key'] and (new['state'] == row['state'] or
            (new['state'] == 'unaligned' and row['state'] == 'ok')), 'Missing or foreign exposure')
    row['state'] = new['state']
    for arm in ARMS:
        cand = new['scores'].get(arm)
        row['signals'][arm] = decision(row['base'], cand, cutoffs[arm])
        if cand:
            row['scores'][arm] = cand


def diagnostics(rows, key, cutoff):
    early = [r for r in rows if r['truth'] and 0 <= r['seconds'] <= 60]
    accepted = [r for r in early if key in r['scores'] and r['scores'][key]['score'] > cutoff]
    tiny = [r for r in early if all(max((b[2]-b[0])*r['size'][0], (b[3]-b[1])*r['size'][1])
                                   <= 48.0001 for b in r['truth'])]
    return dict(any_score=ref.diagnostic(early, key), thresholded=ref.diagnostic(accepted, key),
                small=ref.diagnostic(tiny, key), small_frames=len(tiny),
                small_views=len({x['group'] for x in tiny}),
                no_box=sum(key not in r['scores'] and r['state'] == 'ok' for r in early))


def breakdown(rows, arm, cutoff):
    """Count a camera view once, at its furthest verified step in the minute."""
    groups = {}
    for row in rows:
        groups.setdefault(row['group'], []).append(row)
    tally = Counter()
    for frames in groups.values():
        if any(ref.valid(r, r['signals'][arm]) for r in frames):
            stage = 'reported'
        elif any(ref.valid(r, r['scores'].get(arm, {}).get('box')) and
                 r['scores'][arm]['score'] > cutoff for r in frames):
            stage = 'occupied_by_base'
        elif any(ref.valid(r, r['scores'].get(arm, {}).get('box')) for r in frames):
            stage = 'below_cutoff'
        elif any(arm in r['scores'] for r in frames):
            stage = 'poor_overlap'
        elif any(r['state'] == 'ok' for r in frames):
            stage = 'no_extent'
        else:
            stage = 'no_history_or_alignment'
        tally[stage] += 1
    return dict(tally)


def audit(root, pin, selected):
    home = root/HOME
    motion = root/clips.HOME/'replay'
    latest = home/'replay'
    records = {p: sha(latest/f'{p}.json') for p in scoring.PARTS}
    require(fingerprint(serialize(records)) == pin, 'Predictions changed')
    recipe = read(latest/'plan.json')
    require(recipe == scoring.freeze(root, selected), 'Model or method changed')
    plan = sha(latest/'plan.json')
    prior = {p: sha(motion/f'{p}.json') for p in scoring.PARTS}
    require(fingerprint(serialize(prior)) == scoring.train.tiles.REPLAY, 'Motion source changed')
    frozen = read(motion/'plan.json')
    require(frozen == ref.replay.recipe(root, frozen['device']), 'Changed motion threshold')
    cutoffs = dict(ordered=frozen['cutoff'], **recipe['cutoffs'])

    incidents = read(root/'高敏烟雾/first-minute.json', ref.SILENT)['groups']
    silent = {s['group'] for s in incidents if s['state'] == 'silent'}
    reference = read(root/'时序特征定位/audit.json', ref.photos.AUDIT)['rows']
    previous = read(root/'季节值守/对照汇总.json', ref.dense.PROOF)
    separate = read(motion.parent/'reference/predictions.json', ref.REFERENCE)
    old, days, seen = [], {}, set()
    for part in scoring.PARTS:
        frames, entries = clips.read(root, part)
        bundle = read(motion/f'{part}.json', prior[part])
        require(bundle['plan'] == sha(motion/'plan.json'), 'Different motion plan')
        ref.replay.check(entries, bundle['rows'])
        updates = read(latest/f'{part}.json', records[part])
        require(updates['plan'] == plan and updates['part'] == part, 'Different method')
        scoring.check(scoring.train.tiles.load(root, part), updates['rows'])
        if part in clips.maps.SOURCES:
            labels = [r for r in reference if r['part'] == part]
        elif part == 'reserved':
            labels = separate['rows']
        else:
            rel = '固定机位/双模型/'+part+'.json'
            labels = read(root/'季节值守'/rel, previous['sources'][rel])['rows']
        rows = []
        for f, y, b, update in zip(frames, bundle['rows'], labels, updates['rows'], strict=True):
            row = ref.align(f, y, b, frozen['cutoff'])
            attach(row, update, cutoffs)
            require(row['key'] not in seen, 'Repeated frame')
            seen.add(row['key'])
            row['size'] = f['size']
            rows.append(row)
        if part in clips.maps.SOURCES:
            old.extend(rows)
        if part not in clips.maps.SOURCES or part in ('clear', 'watch'):
            days[part] = dict(frames=len(rows), states=dict(Counter(r['state'] for r in rows)),
                              decisions={m: ref.day(rows, m) for m in DECISIONS})
    early = [r for r in old if r['truth'] and 0 <= r['seconds'] <= 60]
    keep = ('part', 'key', 'group', 'seconds', 'truth', 'signals', 'scores', 'state', 'size')
    exposure_pin = seal(home/'early.json', dict(pin=pin, rows=[{k: r[k] for k in keep} for r in early]))
    return dict(selected=selected, predictions=pin, early=exposure_pin, images=len(seen),
                early_frames=len(early), early_dates=len({r['group'][:8] for r in early}),
                archive={m: ref.archived(old, m, silent) for m in DECISIONS},
                outcomes={m: breakdown(early, m, cutoffs[m]) for m in ARMS},
                diagnostics={m: diagnostics(old, m, cutoffs[m]) for m in SOURCES}, days=days)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('pin')
    parser.add_argument('selected')
    args = parser.parse_args()
    root = args.root.resolve()
    result = audit(root, args.pin, args.selected)
    print('early', result['early'])
    print('summary', seal(root/HOME/'summary.json', result))
