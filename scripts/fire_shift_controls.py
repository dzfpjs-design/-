"""Offline comparison on ten open Project X clips and twenty public GWFP clips.

Camera overlays are a guard against accepting transitions, not ground truth for
the exact field of view. GWFP playback ticks are never treated as camera time.
"""
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from itertools import combinations
from math import isfinite
from pathlib import Path
import sys

import cv2
import numpy as np

from generic_agents import smoke_fixed_view as fixed
from generic_agents.smoke_sequence import SmokeFrame
from scripts import fire_shift_match as candidate
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

# Exact previously opened manifests. No listing, archive or further split access.
CLOCK = '759ad0b1a057e075feee9cc89513a9bb973679e97b3668957461f2ed686212ba'
GWFP = 'eb0cbdc8ef49219c2638996c682b4f564e4c6ae59e83c492f6febb69e069f9d3'
DECODED = 'cd4983e164a6865a69b9e339a07cb8196ce7c2401277f71f7928f3fc17a778bb'
LIMITS = dict(max_adjacent_cs=600, settled_cs=18000, cross_indices=[0, 60, 120, 179])
OFFLINE = dict(acceptance=False, field_evidence=False, training=False)


def checked(path, pin):
    check(not path.is_symlink() and path.resolve() == path.absolute(), 'Unexpected input path')
    return verified_json(path, pin)


def exposure(reading):
    stamp, pose = reading
    moment = datetime.fromisoformat(stamp) - datetime(1970, 1, 1)
    return ((moment.days * 86400 + moment.seconds) * 100 + moment.microseconds // 10000,
            tuple(map(float, pose.split('/'))))


def motion(a, b):
    if a[2] != b[2]:
        return 'zoom'  # Includes simultaneous pan or tilt.
    return 'fixed' if a == b else 'pan'


def cadence(gap):
    return 'under1s' if gap < 100 else '1to2s' if gap <= 200 else 'over2to6s'


def project_pairs(key, rows, excluded):
    """Never bridge a repeated clock, a missing exposure or a frame gap."""
    readings = [exposure(r) if r else (None, None) for _, r, _ in rows]
    counts = Counter(t for t, _ in readings)
    labels = []
    for i in range(len(rows) - 1):
        label = None
        t, a = readings[i]
        u, b = readings[i+1]
        if t is None or u is None:
            excluded['missing_clock'] += 1
        elif counts[t] != 1 or counts[u] != 1:
            excluded['nonunique_clock'] += 1
        elif not 0 < u-t <= LIMITS['max_adjacent_cs']:
            excluded['clock_gap'] += 1
        elif rows[i][2] == rows[i+1][2]:
            excluded['same_file'] += 1
        else:
            label = motion(a, b)
            yield ('adjacent', label, cadence(u-t), key, rows[i][0], key, rows[i+1][0], u-t)
        labels.append(label)

    # Secondary analysis only. Sandwich each continuous PTZ change between
    # two identical readings on either side. Never count as independent events.
    start = None
    for j, label in enumerate(labels):
        if label in ('zoom', 'pan'):
            if j and labels[j-1] == 'fixed':
                start = j
            continue
        if label == 'fixed' and start is not None:
            l, h = start-1, j+1
            t, a = readings[l]
            u, b = readings[h]
            if a != b and u-t <= LIMITS['settled_cs'] and rows[l][2] != rows[h][2]:
                yield ('settled', motion(a, b), 'bracket', key, rows[l][0], key, rows[h][0], u-t)
        start = None


def different_directions(clips):
    """Deliberately pair two different bearings at one site, in both directions.

    Cross-day, same-sequence-index comparisons have no implied simultaneity.
    """
    for (x, site, bearing, kind), (y, other, direction, weather) in combinations(clips, 2):
        if site == other and bearing != direction and kind == weather:
            for i in LIMITS['cross_indices']:
                yield ('direction', kind, 'index', x, i, y, i, None)
                yield ('direction', kind, 'index', y, i, x, i, None)


def prepare(root):
    frames, pairs, clips, excluded = {}, [], [], Counter()
    project = root/'档案时钟与首烟-0110'/'原片'
    index = checked(project/'index.json', CLOCK)
    check(len(index['clocks']) == 10 and not index['field_evidence']
          and not index['acceptance'], 'Unexpected clock split')
    for n, (folder, pin) in enumerate(sorted(index['clocks'].items())):
        key = f'project{n:02d}'
        base = project/folder
        entries = checked(base/'clock.json', pin)['frames']
        opened = [(i, r, sha) for i, (_, r, sha) in enumerate(entries) if sha]
        check(len(opened) == 161 and opened[-1][0]-opened[0][0] == 160, 'Unexpected clip')
        for i, _, sha in opened:
            frames[key, i] = (base/f'{i}.jpg', sha)
        pairs.extend(project_pairs(key, opened, excluded))
    check(sum(p[0] == 'adjacent' for p in pairs) + sum(excluded.values()) == 1600,
          'Unaccounted adjacent pair')

    gwfp = root/'早期烟羽白化-1218'/'fog'
    decoded = checked(gwfp/'decoded.json', DECODED)
    items = checked(gwfp/'index.json', GWFP)['items']
    check(decoded['index'] == GWFP and len(items) == 20, 'Unexpected fog split')
    for n, (item, pin) in enumerate(zip(items, decoded['decoded'], strict=True)):
        src = item['item']
        kind = 'fog' if n % 2 == 0 else 'clear'
        check(src['kind'] == ('fog' if kind == 'fog' else 'control'), 'Unexpected control')
        key = f'{kind}{n//2+1:02d}'
        name = '{day}_{camera}_Q{part}'.format(**src)
        base = gwfp/name
        clip = checked(base/'decoded.json', pin)
        check(clip['video'] == item['video'] and len(clip['rows']) == 180, 'Changed clip')
        for i, ref in enumerate(clip['rows']):
            check(ref['i'] == i and ref['group'] == name, 'Mismatched frame order')
            frames[key, i] = (base/f'{i}.jpg', ref['watch'])
            if i:
                pairs.append(('weather', kind, 'index', key, i-1, key, i, None))
        site, bearing, _ = src['camera'].split('-', 2)
        clips.append((key, site, bearing, kind))
    pairs.extend(different_directions(clips))
    programs = {p.name:digest(p.read_bytes())
                for p in map(Path, (__file__, fixed.__file__, candidate.__file__))}
    plan = dict(clock=CLOCK, gwfp=GWFP, decoded=DECODED, programs=programs, limits=LIMITS,
                cv=cv2.__version__, numpy=np.__version__, pairs=pairs,
                excluded=dict(excluded), **OFFLINE)
    return plan, frames


def read_view(key, i, ref):
    path, expected = ref
    check(path.resolve() == path.absolute(), 'Unexpected image path')
    raw = path.read_bytes()
    check(digest(raw) == expected, 'Unverified image')
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    check(image is not None, 'Invalid frame')
    # Relative indices only. Capture-time tests use the separately pinned clock.
    frame = SmokeFrame('offline', key, key, expected, datetime.fromtimestamp(i, timezone.utc), 0.)
    return fixed.camera_view(frame, image), candidate.prepare(image)


def compare(current, prior):
    if current[0].pixels_sha256 == prior[0].pixels_sha256:
        return None  # Keep both arms on exactly the same set of distinct pictures.
    old = fixed.same_background(current[0], prior[0])
    shift = candidate.estimate(current[1], prior[1])
    if shift is None:
        return old, None
    dx, dy = float(shift.dx), float(shift.dy)
    check(isfinite(dx) and isfinite(dy), 'Invalid shift')
    return old, [dx, dy]


def observe(plan, frames):
    @lru_cache(maxsize=32)
    def load(key, i):
        return read_view(key, i, frames[key, i])

    for n, (_, _, _, a, i, b, j, _) in enumerate(plan['pairs']):
        if n and n % 500 == 0:
            print('pairs', n, flush=True)
        yield compare(load(b, j), load(a, i))


def summarize(plan, pin, results):
    check(results['plan'] == pin and len(results['observations']) == len(plan['pairs']),
          'Different sample or incomplete replay')
    counts, extra_clips = {}, {}
    for p, obs in zip(plan['pairs'], results['observations'], strict=True):
        bucket = '.'.join(p[:3])
        row = counts.setdefault(bucket, dict(skipped_duplicate=0, valid=0, old=0,
                                             estimate=0, both=0, added=0, union=0))
        if obs is None:
            row['skipped_duplicate'] += 1
            continue
        old, vector = obs
        predicted = vector is not None
        check(type(old) is bool and (not predicted or (len(vector) == 2
              and all(isfinite(x) for x in vector))), 'Malformed prediction')
        row['valid'] += 1
        row['old'] += old
        row['estimate'] += predicted
        row['both'] += old and predicted
        row['added'] += predicted and not old
        row['union'] += old or predicted
        if predicted and not old:
            extra_clips.setdefault(bucket, Counter())[p[3]+'-'+p[5]] += 1
    return dict(groups=counts, excluded=plan['excluded'], added_by_clip=extra_clips)


def main(args):
    root, out, mode, *pins = args
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(out.resolve() == out.absolute() and not out.stat().st_mode & 0o077,
          'Require private output directory')
    cv2.setNumThreads(1)
    plan, frames = prepare(Path(root))
    manifest, results = out/'controls-plan.json', out/'controls-observations.json'
    check(not manifest.is_symlink() and not results.is_symlink(), 'Unexpected output link')
    if mode == 'plan' and not pins:
        publish(manifest, plan)
        print('pairs', len(plan['pairs']), 'plan', digest(manifest.read_bytes()))
        return
    check(manifest.is_file() and pins and digest(manifest.read_bytes()) == pins[0],
          'Supply the frozen plan digest')
    publish(manifest, plan)  # Reject code, runtime or pair-list drift before scoring.
    if mode == 'score' and len(pins) == 1:
        data = dict(plan=pins[0], observations=list(observe(plan, frames)), **OFFLINE)
        publish(results, data)
        print('observations', digest(results.read_bytes()))
    elif mode == 'summary' and len(pins) == 2:
        data = checked(results, pins[1])
        report = summarize(plan, pins[0], data)
        path = out/'controls-summary.json'
        check(not path.is_symlink(), 'Unexpected summary link')
        publish(path, dict(plan=pins[0], observations=pins[1], report=report, **OFFLINE))
        print('summary', digest(path.read_bytes()))
    else:
        raise ValueError('Expected plan, score PLAN or summary PLAN OBSERVATIONS')


if __name__ == '__main__':
    main(sys.argv[1:])
