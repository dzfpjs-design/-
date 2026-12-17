"""Secondary retrospective: breakdown of absent signals and historical cross-checks."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from scripts import fire_residual_eval as replay
from scripts import fire_residual_history as history


def scene(paths, spec, training, archive, sealed):
    n, m, c, w = paths
    if spec == replay.VIIRS:
        base, scans = replay.data.prior._read(m, spec[0], spec[2], False)
    else:
        base, scans = replay.data.read(n, m, c, w, spec)
    if not replay.data.night(base, scans):
        raise ValueError('补查不在夜间')
    template, _, recurring = replay.model(training, spec[0])
    grid = replay.data.compose(scans)
    active, old, _ = replay.data.baseline(base, scans, replay.data.AREA)
    scores = history.inspect(grid, template)
    original, _ = replay.previous.equal_budget(
        {p: {'prior': a} for p, (a, _, _) in scores.items() if p not in recurring},
        active, old, 'prior')
    start = min(t[0] for t in scans[spec[2][-1]][0].values())
    known, fixed = history.preceding(archive, start)
    _, fresh = history.preceding(archive, start, lag=1/3)
    other, _ = history.preceding(archive, start, exclude=spec[1])
    blocked = fixed | recurring

    def fuse(points, fraction=.25, **kwargs):
        return history.fuse(scores, original, active, blocked, points, fraction, **kwargs)

    proposals = dict(prior=original, fixed=fuse(set(), 0.),
                     fixed_fast=history.fuse(scores, original, active, fresh | recurring, set(), 0.),
                     sustained=fuse(known, sustained=True), quarter=fuse(known),
                     half=fuse(known, .5), other=fuse(other))
    previous = json.loads(sealed.read_text())
    if original != list(map(tuple, previous['picks']['prior'])):
        raise ValueError('基线与封存记录冲突')
    diagnostics = history.audit(previous['reference_groups'], grid, scores)
    labels, raw, fixed_now, cloud = replay.overpass(paths, spec, base, scans)
    groups = replay.previous.strata(labels, base, cloud)
    metrics = {}
    for key, picks in proposals.items():
        if len(set(picks)) != len(original) or active.intersection(picks):
            raise ValueError('主告警、去重或预算变化')
        delta = set(picks)-set(original)
        additions = replay.data.prior.metrics(picks, labels, raw, fixed_now)
        total = replay.data.prior.metrics(active.union(picks), labels, raw, fixed_now)
        metrics[key] = dict(budget=len(picks), replacements=len(delta),
                            fresh=sum(scores[p][-1] == 6 for p in delta),
                            exact=additions['exact'], single=additions['single_hits'],
                            weak=len(groups['weak'].intersection(picks)),
                            weak_clear=len(groups['weak_clear'].intersection(picks)),
                            far=additions['far'], fixed=additions['static'],
                            groups=total['groups']['matched'])
    return dict(day=spec[0], start=start.isoformat(), diagnoses=diagnostics, metrics=metrics,
                blocked=sorted(blocked), picks=proposals)


def aggregate(rows):
    def tally(items):
        counts = Counter()
        for item in items:
            counts.update(item)
        return dict(counts)
    return dict(diagnoses={k: tally(r['diagnoses'].get(k, {}) for r in rows)
                           for k in ('all', 'single', 'weak', 'weak_clear')},
                methods={k: tally(r['metrics'][k] for r in rows) for k in rows[0]['metrics']})


def main():
    parser = argparse.ArgumentParser()
    for key in ('out', 'neighborhood', 'polar', 'clouds', 'weak'):
        parser.add_argument(key, type=Path)
    parser.add_argument('--stage', choices=('development', 'later', 'cross'), required=True)
    args = parser.parse_args()
    os.umask(0o077)
    paths = args.neighborhood, args.polar, args.clouds, args.weak
    if any(args.out.resolve().is_relative_to(p.resolve()) for p in paths):
        raise ValueError('不可将结果写回输入目录')
    training = replay.train(paths)
    base, _ = replay.data.read(*paths, replay.data.DEV[0])
    archive = history.archive(paths[0], paths[1], base.projection)
    out = args.out/('audit-'+args.stage)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    stages = dict(development=replay.data.DEV, later=replay.data.HOLDOUT, cross=(replay.VIIRS,))
    for spec in stages[args.stage]:
        name = f'{spec[0]}.review.json'
        row = scene(paths, spec, training, archive, args.out/args.stage/name)
        (out/name).write_text(json.dumps(row, allow_nan=False))
        rows.append(row)
        print(spec[0], flush=True)
    summary = aggregate(rows)
    (out/'totals.json').write_text(json.dumps(summary, allow_nan=False, indent=2))
    print(summary['methods']['quarter'])


if __name__ == '__main__':
    main()
