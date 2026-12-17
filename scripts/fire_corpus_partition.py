"""Supplement the locked benchmark using different archive dates and groups."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

from scripts.fire_corpus import CUTOFF, SEEN, collect, metadata, sample, save, sha, verify


def day(s):
    return datetime.strptime(s[:8], '%Y%m%d').date()


def dates_and_views(page, primary):
    dates = {day(row['group']) for row in primary} | {day(d) for d in SEEN}
    groups = set(re.findall(r'href=(\d{8}_[Ff][Ii][Rr][Ee]_[A-Za-z0-9-]+)/index.html', page))
    selected = []
    for name in sorted(groups, key=lambda g:(g[:8],not g.endswith('-c'),sha(g.encode()))):
        when = day(name)
        if name[:8] <= CUTOFF and all(abs((when-d).days) >= 2 for d in dates):
            dates.add(when)
            selected.append(name)
    return selected


def partition(directory, primary):
    selected = dates_and_views((directory/'archive.live.html').read_text(), primary)
    indexed = {}
    stamps = [r['onset'] for r in primary]
    for group in selected:
        file = directory/'catalog'/group/'index.html'
        try:
            onset, frames = sample(file.read_text())
        except ValueError:
            continue
        dated = datetime.fromtimestamp(onset,timezone.utc).date()
        if abs((dated-day(group)).days) > 1 or any(abs(x-onset) < 36*3600 for x in stamps):
            continue
        stamps.append(onset)
        site = group.split('_')[-1].split('-')[0]
        indexed.setdefault(site, []).append(dict(group=group,onset=onset,images=frames))
    # Reserve entire stations to exclude repeated backgrounds across the
    # supplementary development and evaluation sets.
    result = {'development': [], 'holdout': []}
    for site in sorted(indexed, key=lambda s:sha(('stage2:'+s).encode())):
        destination = 'development' if len(result['development']) + len(indexed[site]) <= 20 else 'holdout'
        result[destination].extend(indexed[site])
    return result

def acquire(directory, jobs=4):
    primary = verify(directory, 'manifest')
    if len({r['fire_id'] for r in primary})!=108:
        raise ValueError('First complete the fixed primary archive')
    groups = dates_and_views((directory/'archive.live.html').read_text(), primary)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        if not all(pool.map(lambda s: metadata(directory, s), groups)):
            raise ValueError('Some archive metadata is missing, resume to retry')
    selected = partition(directory, primary)
    save(directory/'supplement-plan.json', selected)
    print({k:len(v) for k,v in selected.items()}, flush=True)
    prior = {row['sha256'] for row in primary}
    for split, items in selected.items():
        target = directory/(split+'.json')
        previous = json.loads(target.read_text()) if target.exists() else []
        got, failed = {}, {}
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            pending = {pool.submit(collect, directory, item): item['group'] for item in items}
            for current in as_completed(pending):
                group = pending[current]
                rows, err = current.result()
                hashes = {row['sha256'] for row in rows}
                if err or len(hashes)!=len(rows) or hashes & prior:
                    failed[group] = err or 'duplicate'
                else:
                    prior.update(hashes)
                    got[group] = [dict(row, split=split) for row in rows]
                    if sum(len(rows) for rows in got.values()) >= len(previous):
                        save(target, [row for name in sorted(got) for row in got[name]])
                save(directory/(split+'-status.json'), dict(complete=len(got),expected=len(items),failed=failed))
        print(split,len(got),len(failed),flush=True)
        if failed or len(got) < {'development':15,'holdout':30}[split]:
            raise RuntimeError('Incomplete partition')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--jobs', type=int, choices=range(1,5), default=4)
    args = parser.parse_args()
    os.umask(0o077)
    if args.download:
        acquire(args.directory, args.jobs)
    for split in ('development', 'holdout'):
        verify(args.directory, split)
