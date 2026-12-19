"""Audit early camera alarms and review-only cues. No live endpoints, training or writes."""
from collections import defaultdict
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
import argparse
import json

from generic_agents.fire_watch_focus import auxiliary
from generic_agents.smoke_sequence import _aligned, _box
from scripts.fire_bench import PRIMARY, SECONDARY

# Ordered image identities, source clocks, dimensions and public boxes, without local filenames.
INDEX = '1a67caf05d7e87a66122be7a33b9b0d4e70d5c8a2126aa1ab8bc8cd00c978818'
REPLAY = '3f23c5587cb292ddffdea08c719ce601f7cbabb26868e2430b493dee722e55b5'


def read_archive(root):
    index = json.loads((root/'index.json').read_bytes())
    keys = ('epoch', 'sha256', 'width', 'height', 'box_xyxy')
    data = [[g['group'], g['clock_points'], [[f[k] for k in keys] for f in g['frames']]]
            for g in index['groups']]
    if sha256(json.dumps(data, sort_keys=True).encode()).hexdigest() != INDEX:
        raise ValueError('Unexpected sequence or annotation')
    saved = (root/'gateway.json').read_bytes()
    if sha256(saved).hexdigest() != REPLAY:
        raise ValueError('Expected the original sealed camera scores')
    run = json.loads(saved)
    plan = run['plan']
    if [plan['primary'], plan['secondary'], plan['threshold']] != [PRIMARY, SECONDARY, .5]:
        raise ValueError('Model or threshold changed')
    source = ((group, clock, frame) for group, clock, frames in data for frame in frames)
    rows = []
    for (group, clock, frame), p in zip(source, run['rows'], strict=True):
        stamp, key, width, height, box = frame
        ref = [v/n for v,n in zip(box, (width,height,width,height), strict=True)] if box else None
        if ((p['group'], p['epoch'], p['source'], p['reference']) != (group, stamp, key, ref)
                or p['offset'] != stamp-clock['challenge'] or p['alarm'] != (p['primary'] >= .5)):
            raise ValueError('Photo, time or position mismatch')
        cue = None if p['alarm'] or p['visibility'] != 'detail' else auxiliary(p['auxiliary'], p['second'], .5)
        rows.append(dict(part='challenge', group=group, stamp=stamp, key=key, alarm=p['alarm'],
                         base=p['box'] if p['alarm'] else None, cue=cue, aux=p['auxiliary'],
                         t=p['offset'], truth=[ref] if ref else [], clock=clock))
    return rows


def _quiet(row):
    # Absence of a reference box never means the camera saw no fire.
    value = row['aux'] if row['aux'] is not None else row.get('restored')
    return (type(value) in (int, float) and 0 <= value < .2 and not row['alarm']
            and not row['base'] and not row['cue'])


def _minutes(rows):
    return (len(set(r['key'] for r in rows)) == len(rows)
            and all(58 <= b['stamp'] - a['stamp'] <= 62 for a, b in pairwise(rows)))


def proposals(rows):
    """Strictly causal comparison. Never use the future or the reference boxes."""
    if len({(r['part'], r['group']) for r in rows}) != 1:
        raise ValueError('One camera sequence required')
    for i, row in enumerate(rows):
        a = _box(row['cue'])
        if row['alarm'] or row['base'] or not a:
            continue
        yield 'local', row
        if not i or not _minutes(rows[i-1:i+1]):
            continue
        previous = rows[i-1]
        b = _box(previous['cue'])
        if previous['alarm'] or previous['base'] or not b or not _aligned(a, b, .5):
            continue
        yield 'repeated', row
        if i >= 6 and _minutes(rows[i-6:i+1]) and all(_quiet(r) for r in rows[i-6:i-1]):
            yield 'after_quiet', row


def matched(row, field):
    if not row.get('truth'):
        return None
    box = _box(row.get(field))
    return bool(box and any(_aligned(box, expected, .5) for expected in row['truth']))


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row['part'], row['group']].append(row)
    totals = {}
    for key in ('local', 'repeated', 'after_quiet'):
        frames = correct = unknown = sequences = early = 0
        for group in groups.values():
            cues = [r for kind, r in proposals(group) if kind == key]
            frames += len(cues)
            correct += sum(matched(r, 'cue') is True for r in cues)
            unknown += sum(matched(r, 'cue') is None for r in cues)
            sequences += bool(cues)
            early += any(matched(r, 'cue') and 0 <= r['t'] <= 60 for r in cues)
        totals[key] = dict(frames=frames, sequences=sequences, aligned=correct, unknown=unknown, early=early)
    return totals


def analyze(root):
    from scripts.fire_auxiliary_score import join
    events, controls = join(root)
    scores = read_archive(root/'三机位时序核对-1219')
    current = {}
    for row in scores:
        group = row['group']
        if group in current:
            continue
        series = [r for r in scores if r['group'] == group]
        def first(field, candidates):
            return next((r['t'] for r in candidates if matched(r, field)), None)
        current[group] = dict(annotated=sum(bool(r['truth']) for r in series),
            first_alarm=next((r['t'] for r in series if r['alarm']), None),
            first_aligned_alarm=first('base', series),
            first_pair_after_quiet=first('cue', [r for k,r in proposals(series) if k == 'after_quiet']))
    return dict(challenge=current, historical=summarize(events), background=summarize(controls))



def review(folder):
    """Create a local, read-only view next to the privately retained originals."""
    from datetime import datetime
    from urllib.parse import quote
    from zoneinfo import ZoneInfo
    import os

    scores = read_archive(folder)
    index = json.loads((folder/'index.json').read_bytes())
    wire = json.loads((folder/'gateway.json').read_bytes())['rows']
    pages = []
    for group in index['groups']:
        baseline = group['clock_points']['challenge']
        frames = []
        for frame in group['frames']:
            path = Path(frame['file']).resolve(strict=True)
            if (not path.is_relative_to(folder.parent) or path.suffix.lower() != '.jpg'
                    or sha256(path.read_bytes()).hexdigest() != frame['sha256']):
                raise ValueError('Unverified local picture')
            source = quote(os.path.relpath(path, folder))
            r = wire[sum(len(g['frames']) for g in pages) + len(frames)]
            stamp = datetime.fromtimestamp(frame['epoch'], ZoneInfo('America/Los_Angeles'))
            frames.append(dict(photo=source, width=frame['width'], height=frame['height'],
                               time=stamp.strftime('%H:%M:%S'), sec=frame['epoch']-baseline,
                               primary=r['box'] if r['alarm'] else None,
                               other=auxiliary(r['auxiliary'],r['second'],.5) if r['visibility']=='detail' else None,
                               truth=r['reference'], p=r['primary'], s=r['auxiliary']))
        name = group['group'].split('_', 2)
        pages.append(dict(name=name[1], station=name[2], date=name[0], frames=frames,
                          marks={k:v-baseline for k,v in group['clock_points'].items()}))
    if sum(len(g['frames']) for g in pages) != len(scores):
        raise ValueError('Incomplete review')
    template = Path(__file__).with_suffix('.html').read_text()
    data = json.dumps(pages, ensure_ascii=False).replace('<', r'\u003c')
    (folder/'三机位首烟核对.html').write_text(template.replace('/*ARCHIVE*/[]', data))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--review', action='store_true')
    args = cli.parse_args()
    if args.review:
        review(args.root.resolve()/'三机位时序核对-1219')
    print(json.dumps(analyze(args.root), sort_keys=True))
