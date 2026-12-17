"""Read-only AHI replay. No download or production imports beyond offline baseline."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

from scripts import fire_lagthermal_signal as signal
from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_eval as old
from scripts import fire_residual_eval as audit


def validate(scans, spec):
    day, _, slots, *_ = spec
    if len(scans) != 3 or tuple(scans) != slots:
        raise ValueError('missing, repeated or reversed scans')
    for slot, (stamps, _) in scans.items():
        target = datetime.strptime(day + slot, '%Y-%m-%d%H%M')
        for y in range(data.AREA[2], data.AREA[3]+1):
            pair = stamps.get(y)
            if not pair or len(pair) != 2 or any(
                    not isinstance(t, datetime) or t.utcoffset() is None
                    or t.utcoffset().total_seconds() != 0
                    or abs((t.replace(tzinfo=None)-target).total_seconds()) > 900 for t in pair):
                raise ValueError('missing or off-date AHI timestamp')


def read(paths, spec):
    if spec in (audit.DAY, audit.VIIRS):
        base, scans = data.prior._read(paths[1], spec[0], spec[2], False)
    else:
        base, scans = data.read(*paths, spec)
    validate(scans, spec)
    if data.night(base, scans) != (spec != audit.DAY):
        raise ValueError('unexpected day/night status')
    return base, scans


def train(paths):
    train_days = {}
    for spec in data.DEV:
        base, scans = read(paths, spec)
        grid = data.compose(scans)
        labels, _, fixed = data.controls(*paths[:2], spec, base, scans)
        train_days[spec[0]] = (signal.spatial.learn_day(grid, old.singles(labels)),
                               signal.sample_background(grid), fixed)
    return train_days


def model(training, day):
    import numpy as np
    if set(training) != {s[0] for s in data.DEV}:
        raise ValueError('invalid development dates')
    dates = sorted(set(training) - {day})
    kernel = signal.spatial.template([training[d][0] for d in dates])
    rho = np.median(np.stack([signal.daily_correlations(training[d][1], kernel)
                              for d in dates]), axis=0)
    recurring = old.recurrent({d: training[d][2] for d in dates}, day)
    return kernel, rho, recurring, dates


def scene(paths, spec, training):
    day = spec[0]
    base, scans = read(paths, spec)
    if spec == audit.DAY:
        active, _, _, count = data.prior.predict(base, scans, data.AREA)
        return dict(day=day, valid=count, primary=len(active),
                    added=len(signal.replace_tail([], {}, active, set(), night=False)))
    kernel, rho, blocked, dates = model(training, day)
    grid = data.compose(scans)
    active, original, valid = data.baseline(base, scans, data.AREA)
    scored, extra = signal.inspect(grid, data.AREA, kernel, rho)
    prior, fallback = old.equal_budget({p: v for p, v in scored.items() if p not in blocked},
                                       active, original, 'prior')
    revised = signal.replace_tail(prior, extra, active, blocked, night=True)
    if spec in data.HOLDOUT:
        sealed = json.loads((paths[0]/'independent'/f'{day}.review.json').read_text())
        if prior != list(map(tuple, sealed['picks']['guarded'])):
            raise ValueError(f'baseline replay drift on {day}')
    sea, _, sea_n = data.baseline(base, scans, data.WATER)
    _, sea_extra = signal.inspect(grid, data.WATER, kernel, rho)
    sea_picks = signal.spatial.pick(sea_extra, sea, data.prior.weak.CAPACITY, 'pooled')
    # Current overpass and cloud labels are read only after the queues are final.
    labels, raw, fixed, cloud = audit.overpass(paths, spec, base, scans)
    strata = old.strata(labels, base, cloud)
    if any('prior' not in v for v in scored.values()):
        raise ValueError('missing original signal for diagnosis')
    rows = audit.residual(labels, strata, active, set(prior), set(revised), blocked, scored)
    metrics = {}
    for key, queue in [('prior', prior), ('pooled', revised)]:
        pts = set(queue)
        if len(pts) != len(original) or pts & active:
            raise ValueError('budget or primary exclusion failure')
        add = data.prior.metrics(pts, labels, raw, fixed)
        metrics[key] = dict(budget=len(pts), exact=add['exact'], far=add['far'], static=add['static'],
                            groups=len(audit.touched(labels, active | pts)),
                            **{k: len(pts & subset) for k, subset in strata.items()})
    missing = [r for r in rows if r['reason'] == 'no_same_cell_candidate']
    overlap = [r for r in missing if set(map(tuple, r['cells'])) & extra.keys()]
    additions = sorted(set(revised) - set(prior))
    evidence = [r for r in overlap if r['after']]
    if spec in data.HOLDOUT and metrics['prior']['groups'] != sealed['methods']['guarded']['combined']:
        raise ValueError('reference or assignment drift')
    counts = dict(references=len(rows), primary=len(audit.touched(labels, active)),
                  missed_candidates=len(missing), candidates=len(extra), extra_overlap=len(overlap),
                  new_from_missing=len(evidence), extra_weak_clear=sum(x['weak_clear'] for x in overlap),
                  replaced=len(additions), added_exact=len(set(additions) & labels.keys()),
                  gained=sum(r['after'] and not r['before'] for r in rows),
                  lost=sum(r['before'] and not r['after'] for r in rows),
                  fallback=fallback, sea=sea_n, sea_extra=len(sea_picks), valid=valid)
    return dict(day=day, calibration=dates, rho=rho.tolist(),
                denominators=signal.denominators(rho).tolist(), counts=counts,
                picks=dict(prior=prior, pooled=revised), metrics=metrics,
                inserted=[dict(cell=p, **extra[p]) for p in additions],
                candidates=[dict(cell=p, **v) for p, v in sorted(extra.items())],
                changes=[r for r in rows if r['before'] != r['after']])


def total(rows):
    def add(items):
        values = Counter()
        for item in items:
            values.update(item)
        return dict(values)
    return dict(counts=add(r['counts'] for r in rows),
                metrics={k: add(r['metrics'][k] for r in rows) for k in ('prior', 'pooled')})


def save(path, payload):
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2)
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile(mode='w', encoding='utf8', dir=path.parent, delete=False) as out:
        out.write(text + '\n')
    Path(out.name).replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('paths', type=Path, nargs=4, metavar='DIR')
    parser.add_argument('--stage', choices=('development', 'later', 'cross', 'all'), default='all')
    args = parser.parse_args()
    stages = dict(development=sorted(data.DEV), later=data.HOLDOUT, cross=(audit.VIIRS, audit.DAY))
    root = args.output
    if any(root.resolve().is_relative_to(p.resolve()) for p in args.paths):
        raise ValueError('output must be separate from source archives')
    root.mkdir(parents=True, exist_ok=True)
    save(root/'status.json', dict(stage='training'))
    training = train(args.paths)
    for stage, specs in stages.items():
        if args.stage not in ('all', stage):
            continue
        folder = root/stage
        folder.mkdir(exist_ok=True)
        rows = []
        for spec in specs:
            save(root/'status.json', dict(stage=stage, processing=spec[0]))
            row = scene(args.paths, spec, training)
            save(folder/f'{spec[0]}.json', row)
            if spec != audit.DAY:
                rows.append(row)
            print(stage, spec[0], row.get('counts', {}).get('replaced', '-'), flush=True)
        save(folder/'totals.json', total(rows))
    save(root/'status.json', dict(stage=args.stage, complete=True))


if __name__ == '__main__':
    main()
