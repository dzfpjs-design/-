"""Additional colour camera dates from FIgLib. No inference or operational writes."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import os
import re
from urllib.parse import unquote

from scripts.fire_corpus import BASE, FILTER, request, save, sha
from scripts.fire_fresh_source import freeze, read, require
from scripts.fire_unseen import ARCHIVE, FILE, ZONE, exclusion

EXTRA = re.compile(r'(\d{8})(?:\.\d{6})?-(.+?)-([A-Za-z0-9]+-[A-Za-z0-9]+-mobo-c)')
SKIP = re.compile(FILTER + '|cardboard|fallbrook_rv|fireinmexico|mulch', re.I)


def folders(text):
    names = set(re.findall(r'''href=['"]?(\d{8}(?:-|\.\d{6}-)[a-zA-Z0-9_.-]+)/index\.html''', text))
    return sorted(g for g in names if g.endswith('-mobo-c') and not SKIP.search(g))


def times(text):
    stamps = defaultdict(dict)
    for link, name in re.findall(r'<a href=([^>]+)>([^<]*\.jpg)</a>', text):
        name = name.replace('+', '%2B')
        match = FILE.fullmatch(name)
        require(match and link in (name, name + '%2B'), 'Unexpected file link')
        stamp, offset = int(match[1]), int(unquote(match[2]))
        require(offset not in stamps[stamp], 'Duplicate archive entry')
        stamps[stamp][offset] = name
    votes = Counter(s - t for s, offsets in stamps.items() for t in offsets)
    anchors = [s for s, count in votes.items() if count == len(stamps)]
    require(len(anchors) == 1, 'Missing or inconsistent camera clock')
    zero, frames = anchors[0], []
    for stamp, options in sorted(stamps.items()):
        t = stamp-zero
        require(set(options) <= {t, -t}, 'Conflicting archive offset')
        # Preserve gaps and the first available exposure. Never fill or interpolate.
        if -730 <= t <= 610:
            frames.append(dict(stamp=stamp, t=t, href=options[t]))
    require(any(0 <= x['t'] <= 60 for x in frames), 'No onset exposure')
    return zero, frames


def plan(root, out):
    out.mkdir(parents=True, exist_ok=True)
    index = request(BASE+'index.html', out/'archive.html')
    require(sha(index) == ARCHIVE, 'Revisit archive versions')
    dates, fr, sat = exclusion(root)
    dates.update(r['group'][:8] for r in read(root/'独立首烟/truth/groups.json'))
    warnings = set()
    for path in (root/'样本库/labels', root/'盲测/ustc-labels'):
        for pattern in ('*mislabeled*.txt', '*night*.txt', '*black_and_white*.txt'):
            for f in sorted(path.glob(pattern)):
                warnings.update(f.read_text().split())
    choices = folders(index.decode())
    require(len(choices) == 46, 'Revisit new folder inventory')
    selected, seen, omitted = [], set(), {}
    for group in choices:
        match = EXTRA.fullmatch(group)
        require(match and '..' not in group, 'Not a camera folder')
        day, incident, camera = match.groups()
        require(day not in dates and group not in warnings, 'Overlapping date or prior warning')
        html = request(BASE+group+'/index.html', out/'catalog'/group/'index.html')
        zero, frames = times(html.decode())
        clock = datetime.fromtimestamp(zero, ZONE)
        require(clock.strftime('%Y%m%d') == day and
                (group[8] != '.' or clock.strftime('%H%M%S') == group[9:15]), 'Clock discrepancy')
        # First series per view/day. Re-announcing a plume an hour later is not a new fire.
        if (camera, day) in seen:
            omitted[group] = 'later onset for same camera and day'
            continue
        seen.add((camera, day))
        selected.append(dict(group=group, zero=zero, day=day, incident=incident, camera=camera,
                             site=camera.split('-')[0], wall=clock.isoformat(), catalog=sha(html),
                             daytime=7 <= clock.hour < 19, frames=frames,
                             other_day_overlap=day in fr or day in sat))
    data = dict(archive=ARCHIVE, excluded_days=sha(','.join(sorted(dates)).encode()),
                selected=selected, omitted=omitted)
    freeze(out/'plan.json', data)
    print('views, dates, exposures, pin', len(selected), len({a['day'] for a in selected}),
          sum(len(a['frames']) for a in selected), sha((out/'plan.json').read_bytes()))
    return data


def jobs(plan):
    work = []
    for series in plan['selected']:
        group = series['group']
        for row in series['frames']:
            key = sha((group+'/'+row['href']).encode())
            work.append((row['t'], group, row['href'], key))
    # Start with the onset and preceding images, regardless of the event's name.
    return sorted(work, key=lambda x: (abs(x[0]), x[0], x[1]))


def fetch(out, data):
    def get(item):
        _, group, href, key = item
        require(EXTRA.fullmatch(group) and '..' not in group and FILE.fullmatch(href), 'Bad job')
        try:
            raw = request(BASE+group+'/'+href, out/'frames'/(key+'.jpg'), jpeg=True)
            return dict(key=key, digest=sha(raw), length=len(raw))
        except Exception as exc:
            return dict(key=key, error=type(exc).__name__)

    records = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for row in pool.map(get, jobs(data)):
            records.append(row)
            if len(records) % 10 == 0:
                save(out/'progress.json', records)
            if len(records) % 100 == 0:
                print(len(records), 'errors', sum('error' in x for x in records), flush=True)
    save(out/'progress.json', records)
    require(not any('error' in x for x in records), 'Retry incomplete transfer')
    freeze(out/'received.json', records)
    print('complete', len(records), sha((out/'received.json').read_bytes()))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('out', type=Path)
    cli.add_argument('--fetch', action='store_true')
    args = cli.parse_args()
    os.umask(0o077)
    batch = plan(args.root, args.out)
    if args.fetch:
        fetch(args.out, batch)
