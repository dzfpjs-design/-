"""Previous-week baselines for the open Queensland development points. Offline use only."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import json
import math
from multiprocessing import get_context
import os
from pathlib import Path
import statistics
import sys

from generic_agents import fire_hsd as hsd
from scripts.fire_nsw_archive import directory, require, satellite
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts import fire_qld_pass as study

DAYS = (7, 14, 21, 28)
FIELDS = ('excess07_k', 'excess_delta_k')
CLOCKS = ('observed_at', 'observed13_at')
BUDGETS = (5, 10, 20)


def plan(root):
    panel = verified_json(root/study.SOURCE/'panels.json', study.PANELS)['partitions']['development']
    targets, _ = study.trial.cases(panel)
    urls = {}
    for slot, pt in targets.values():
        part = hsd.segment_number(*pt)
        for day in DAYS:
            past = slot - timedelta(days=day)
            require(past.year == 2023 and past < slot, 'Only earlier development dates are permitted')
            for band in (7, 13):
                name, url = study.trial.panels.band_file(past, band, part)
                urls[name] = url
    require(len(targets)==113 and len(urls)==606, 'Changed selection')
    out = directory((root/study.DEST).parent/'跨日背景')
    publish(out/'plan.json', dict(panels=study.PANELS, targets=sorted(targets), urls=urls, days=DAYS,
            min_days=3, score_fields=FIELDS, max_clock_skew_s=60, budgets=BUDGETS, **study.polar.OFFLINE))
    return out, urls, targets


def safe(root, name):
    path = root/name
    for p in (path, root/(name+'.source')):
        require(p.resolve()==p.absolute() and not p.is_symlink(), 'Unsafe file')
    return path


def acquire(root):
    out, urls, _ = plan(root)
    folder = directory(out/'scans')
    require(not (out/'scans.json').exists(), 'Already frozen')
    def receive(name):
        safe(folder, name)
        return satellite.fetch(folder, name, urls[name])

    files, failures = {}, 0
    with ThreadPoolExecutor(5) as pool:
        jobs = {pool.submit(receive, name): name for name in sorted(urls)}
        for i, job in enumerate(as_completed(jobs), 1):
            try:
                files[jobs[job]] = job.result()
            except (ValueError, OSError) as exc:
                failures += 1
                if failures < 4:
                    print('retry needed', jobs[job], type(exc).__name__, flush=True)
            if i % 40 == 0 or i == len(jobs):
                print('acquired', len(files), 'of', len(urls), 'retry', failures, flush=True)
    require(not failures, 'Retry with the same plan to resume')
    publish(out/'scans.json', dict(plan=digest((out/'plan.json').read_bytes()), files=files, **study.polar.OFFLINE))
    print(digest((out/'scans.json').read_bytes()), 'missing', sum(v is None for v in files.values()))

def valid(row):
    return (row.get('quality') == 'usable' and row.get('daylight') in ('day', 'night')
            and type(row.get('anomaly')) is bool and all(type(row.get(k)) in (int, float)
            and math.isfinite(row[k]) for k in FIELDS))


def comparable(current, previous, day):
    if not valid(previous):
        return previous.get('quality') if previous.get('quality') != 'usable' else 'incomplete'
    if current['daylight'] != previous['daylight']:
        return 'different_light'
    if current['pixel'] != previous['pixel']:
        return 'different_pixel'
    for key in CLOCKS:
        try:
            a, b = (datetime.fromisoformat(frame[key]) for frame in (current, previous))
        except (ValueError, TypeError, KeyError):
            return 'clock'
        if (not a.tzinfo or not b.tzinfo or a.year != 2023 or b.year != 2023 or day not in DAYS
                or abs(a-b-timedelta(days=day)) > timedelta(seconds=60)):
            return 'clock'
    return 'ok'


def correction(current, history):
    # Do not use fire perimeters, cloud post-checks, power or labels for ranking.
    require(set(history) == set(DAYS), 'Incomplete time series')
    if not valid(current):
        return dict(reason='current_unavailable')
    status = {str(d): comparable(current, history[d], d) for d in DAYS}
    days = [day for day in DAYS if status[str(day)] == 'ok']
    if len(days) < 3:
        return dict(reason='insufficient_history', status=status)
    normal = {k:statistics.median(history[day][k] for day in days) for k in FIELDS}
    return dict(reason='paired', status=status, normal=normal,
                reference=round(min(current[k] for k in FIELDS), 5),
                corrected=round(min(current[k]-normal[k] for k in FIELDS), 5))


def diagnose(job):
    folder, slot, pt, current = job
    history = {}
    for d in DAYS:
        past = slot - timedelta(days=d)
        require(past.year == slot.year == 2023, 'Reserved year')
        report = study.trial.study.service.score(folder, past, *pt)
        require(report['pixel'] in (None, list(hsd._pixel(*pt))), 'Native position changed')
        history[d] = report
    return dict(history=history, comparison=correction(current, history))


def validate(folder, urls, pins):
    require(urls.keys() == pins.keys(), 'Missing planned date')
    for name, url in urls.items():
        p, side = safe(folder, name), folder/(name+'.source')
        pin = pins[name]
        if pin is None:
            require(not p.exists() and not side.exists(), 'Replacement for a missing band')
            continue
        require(0 < p.stat().st_size <= hsd.MAX_COMPRESSED_BYTES and digest(p.read_bytes()) == pin,
                'Changed band')
        receipt = dict(url=url, sha256=pin, size=p.stat().st_size)
        require(side.is_file(), 'Source identity missing')
        require(json.loads(side.read_bytes()) == receipt, 'Source identity mismatch')
    require({p.name for p in folder.glob('*.bz2')} == {n for n,v in pins.items() if v},
            'Unplanned satellite segment')


def top(rows, score, size):
    # A tied block straddling the budget is left out in full.
    ranked = sorted(rows, key=lambda k: rows[k][score], reverse=True)
    if len(ranked) <= size:
        return ranked
    boundary = rows[ranked[size]][score]
    return [k for k in ranked[:size] if rows[k][score] > boundary]


def compare(rows, labels):
    require(rows.keys()==labels.keys(), 'Different cases')
    reasons = {k:v['comparison']['reason'] for k,v in rows.items()}
    # Comparability with VIIRS is only a condition of the retrospective
    # comparison. The point ranking never receives the reference timestamp.
    for key, reason in reasons.items():
        if reason != 'current_unavailable' and not labels[key]['eligible']:
            reasons[key] = 'time_mismatch'
    paired = {k:rows[k]['comparison'] for k,reason in reasons.items() if reason=='paired'}
    outcomes = {}
    for light in ('day', 'night'):
        subset = {k:c for k,c in paired.items() if labels[k]['light'] == light}
        reports = {}
        for limit in BUDGETS:
            rank = {}
            for method in ('reference', 'corrected'):
                keys = top(subset, method, limit)
                rank[method] = dict(count=len(keys), by_group=Counter(labels[k]['group'] for k in keys),
                                    keys=keys)
            reports[str(limit)] = rank
        outcomes[light] = dict(groups=Counter(labels[k]['group'] for k in subset), top=reports)
    return dict(paired=len(paired), light=outcomes,
                reasons={g:Counter(reasons[k] for k in rows if labels[k]['group']==g)
                         for g in sorted({v['group'] for v in labels.values()})})


def run(root, pin):
    out, urls, targets = plan(root)
    files = verified_json(out/'scans.json', pin)
    require(files['plan']==digest((out/'plan.json').read_bytes()), 'Unexpected baseline archive')
    folder = directory(out/'scans')
    validate(folder, urls, files['files'])
    original = root/study.SOURCE
    pred = verified_json(original/'predictions.json', study.PINS['predictions.json'])['records']
    require(pred.keys()==targets.keys(), 'Prediction mismatch')
    keys = sorted(targets)
    jobs = [(folder, *targets[k], pred[k]['current']) for k in keys]
    with ProcessPoolExecutor(4, mp_context=get_context('spawn')) as pool:
        rows = dict(zip(keys, pool.map(diagnose, jobs), strict=True))
    dest = out/'scores.json'
    publish(dest, dict(scans=pin, current=study.PINS['predictions.json'], rows=rows,
                       post_hoc=True, **study.polar.OFFLINE))
    labels = verified_json(original/'results.json', study.PINS['results.json'])['records']
    results = compare(rows, labels)
    publish(out/'ranking.json', dict(source=digest(dest.read_bytes()), labels=study.PINS['results.json'],
            results=results, post_hoc=True, **study.polar.OFFLINE))
    print('paired', results['paired'], 'of', len(keys), digest((out/'ranking.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    if len(sys.argv) != 3:
        raise SystemExit('fire_qld_baseline ROOT acquire|SCANS_SHA256')
    if sys.argv[2]=='acquire':
        acquire(Path(sys.argv[1]))
    else:
        run(Path(sys.argv[1]), sys.argv[2])
