"""Offline prior-cue replay. Supply independent SHA-256 pins recorded before comparison.

Reads only protocol.json, scores.json and numbered scores/*.json. Prints aggregates.
Pins bind inputs and predictions, but cannot establish blind evaluation, incident
identity, smoke onset or absence of fire. A lost cue is not a verified missed fire.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from generic_agents.smoke_sequence import _aligned, _box, _unit
from scripts.fire_bench import PRIMARY, SECONDARY

METHOD = 'PIL RGB thumbnail(1280,720), JPEG quality=72 optimize=False, _decode, raw detector boxes'
POLICY = 'alarm p>=.50; prompt p>=.20 or s>=.50; local if any qualifying box area<.15; never suppress alarms'
OVERLAP = 'prior any in [-300,0), continuous when every sampled frame hits and successive gaps<=90s; location IoU>=.40'
SELECTION = 'eligible historical groups with at least one -300<=t<0 and one 0<=t<60, retain t<=60'
SOURCES = ('manifest', 'development', 'holdout')


def require(ok):
    if not ok:
        raise ValueError('Inconsistent or incomplete prior-cue archive')


def checked(path, expected):
    require(not path.is_symlink())
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected)
    return json.loads(raw)


@dataclass(frozen=True)
class Frame:
    t: int
    alarm: bool
    boxes: tuple

    @property
    def local(self):
        return tuple(b for b in self.boxes if (b[2]-b[0]) * (b[3]-b[1]) < .15)


def frame(t, row):
    boxes = []
    for key, location, threshold in (('primary', 'box', .20), ('secondary', 'secondary_box', .50)):
        value, raw = row[key], row[location]
        box = _box(raw)
        require(_unit(value) and (raw is None or box is not None))
        if value >= threshold:
            require(box is not None)
            boxes.append(box)
    return Frame(t, row['primary'] >= .50, tuple(boxes))


def load(folder, plan_pin, score_pin):
    plan = checked(folder/'protocol.json', plan_pin)
    require(plan['models'] == [PRIMARY, SECONDARY] and plan['method'] == METHOD
            and plan['policy'] == POLICY and plan['overlap'] == OVERLAP and plan['selection'] == SELECTION)
    index = checked(folder/'scores.json', score_pin)
    require(index['plan'] == plan_pin and not (folder/'scores').is_symlink())
    rows = []
    for name, pin in sorted(index['parts'].items(), key=lambda item: int(item[0].split('.')[0])):
        require(name == f'{len(rows):03}.json')
        part = checked(folder/'scores'/name, pin)
        require(part['plan'] == plan_pin and part['rows'])
        rows.extend(part['rows'])

    groups, identifiers, seen = defaultdict(list), {}, set()
    for image, row in zip(plan['images'], rows, strict=True):
        key, group, view = image['key'], image['group'], image['view']
        require(re.fullmatch('[0-9a-f]{64}', key) and key == row['key'] and key not in seen
                and re.fullmatch('[0-9a-f]{64}', row['jpeg']))
        seen.add(key)
        t, stamp = image['t'], image['stamp']
        source, tier, link = image['source'], image['tier'], image['link']
        require(type(t) is int and -300 <= t <= 60 and type(stamp) is int and group and view
                and source in SOURCES and tier in ('strict', 'focus', 'linked', 'unlinked')
                and bool(link) == (tier != 'unlinked'))
        identity = (source, tier, link, view, stamp-t)
        require(identifiers.setdefault(group, identity) == identity)
        groups[group].append(frame(t, row))
    require(groups)
    buckets = {k: [] for k in ('all', *SOURCES, 'linked', 'unlinked', 'focus', 'strict')}
    for group, series in groups.items():
        source, tier, link, _, _ = identifiers[group]
        series.sort(key=lambda x: x.t)
        require(series[0].t < 0 and any(0 <= x.t < 60 for x in series)
                and len({x.t for x in series}) == len(series))
        for k in ('all', source, 'linked' if link else 'unlinked'):
            buckets[k].append(series)
        if tier in ('strict', 'focus'):
            buckets['focus'].append(series)
        if tier == 'strict':
            buckets['strict'].append(series)
    return buckets


def replay(series, local_only):
    """Three counterfactual vetoes. Never veto alarms or use a later frame as support."""
    prior = continuous = False
    chain = ()
    last = first = None
    kept = {'any': None, 'continuous': None, 'spatial': None}
    for x in series:
        boxes = x.local if local_only and not x.alarm else x.boxes
        if x.t < 0:
            prior |= bool(boxes)
            chain, continuous = boxes, bool(boxes)
        else:
            continuous = continuous and bool(boxes) and x.t-last <= 90
            chain = tuple(b for b in boxes if any(_aligned(a, b, .40) for a in chain)) if continuous else ()
            if boxes:
                if first is None:
                    first = x.t
                for rule, veto in (('any', prior), ('continuous', continuous), ('spatial', len(chain) == len(boxes))):
                    if kept[rule] is None and (x.alarm or not veto):
                        kept[rule] = x.t
        last = x.t
    return first, prior, kept


def summarize(groups, end):
    totals = Counter(groups=len(groups))
    effects = {mode: Counter() for mode in ('all_cues', 'local_or_alarm')}
    for group in groups:
        series = [x for x in group if x.t <= end]
        for span, part in (('prior', [x for x in series if x.t < 0]), ('window', [x for x in series if x.t >= 0])):
            totals[span+'_frames'] += len(part)
            for kind, hits in (('alarm', [x for x in part if x.alarm]), ('cue', [x for x in part if x.boxes]),
                               ('local', [x for x in part if x.local]), ('broad_only', [x for x in part if x.boxes and not x.local])):
                totals[f'{span}_{kind}_frames'] += len(hits)
                totals[f'{span}_{kind}_groups'] += bool(hits)
        for mode, stats in effects.items():
            first, prior, kept = replay(series, mode == 'local_or_alarm')
            stats['cued_groups'] += first is not None
            stats['also_prior'] += first is not None and prior
            for rule, stamp in kept.items():
                stats[rule+'_lost'] += first is not None and stamp is None
                stats[rule+'_delayed'] += stamp is not None and stamp > first
    return dict(counts=totals, **effects)


def report(folder, plan_pin, score_pin):
    buckets = load(folder, plan_pin, score_pin)
    return dict(scope='Historical groups only. Prior frames are not verified fire-free. '
                      'Cue loss measures neither missed fires nor live latency. Strata overlap.',
                windows={name: {k: summarize(v, end) for k, v in buckets.items()}
                         for name, end in [('0<=t<60', 59), ('0<=t<=60', 60)]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--plan-sha256', required=True)
    parser.add_argument('--scores-sha256', required=True)
    args = parser.parse_args()
    try:
        result = report(args.folder, args.plan_sha256, args.scores_sha256)
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        parser.error('Archive missing, malformed or inconsistent with supplied pins')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
