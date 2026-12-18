"""Pair frozen camera decisions with visible-smoke labels. Never count camera views as fires."""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path

from scripts import fire_crop_localization as archive
from scripts.fire_bench import PRIMARY, SECONDARY, THRESHOLD, _read
from scripts.fire_onset_rank import iou
from scripts.fire_pair_data import freeze

PARTS = ('timeline', 'fresh', 'extra')
AUX = ('2c924f7163c1d2e01ad440bfd8da7978b82486a6eb87e6888ccb146b378e5ebf',
       '0984804dfc2cc302017be12df66c75c271db5395bde997bb568bbb5ff87321b3')
METHODS = ('alarm', 'review_only', 'follow_up', 'weak_only', 'review_candidate')
WINDOWS = ('archive', 'archive_strict', 'first_label', 'ten_minutes', 'whole')


def supplemental_scores(root):
    """Recover secondary scores for low-primary frames only. Never add a crop or change an alarm."""
    photos = archive.read(root, archive.SOURCES['timeline'][1])
    old = archive.extra_references(root, {r['digest'] for r in photos})
    extra = {}
    for path in (root/'事故核对/单次放大定位/missing').glob('*.json'):
        for row in json.loads(path.read_bytes())['rows']:
            if row['key'] in extra or row['key'] in old:
                raise ValueError('Repeated auxiliary frame')
            extra[row['key']] = row
    if (archive.digest(old), archive.digest(extra)) != AUX:
        raise ValueError('Unrecognized replay of the secondary model')
    return {key: v['score'] for key, v in {**old, **extra}.items()}


def box_valid(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)


def pair(score, aux, box, truth):
    """The follow-up flag includes alarms. A weak frame has no saved review location."""
    if (not math.isfinite(score) or not 0 <= score <= 1 or
            (aux is not None and not 0 <= aux <= 1) or (score < .2 and aux is None)
            or (box is not None and not box_valid(box)) or not all(map(box_valid, truth))):
        raise ValueError('Bad score or box')
    alarm = score >= THRESHOLD
    if alarm and not box:
        raise ValueError('Missing alarm box')
    follow = box is not None
    weak = not follow and (score >= .2 or aux >= .5)
    center = overlap = None
    if truth and follow:
        x, y = (box[0]+box[2])/2, (box[1]+box[3])/2
        center = any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in truth)
        overlap = max(iou(box, target) for target in truth)
    return dict(score=score, aux=aux, box=box, truth=truth, alarm=alarm, follow_up=follow,
                review_only=follow and not alarm, weak_only=weak, review_candidate=not alarm and (follow or weak),
                center=center, iou=overlap)


def load(root):
    aux = supplemental_scores(root)
    seen = set()
    rows = []
    for part in PARTS:
        folder, frames, baseline, labels = archive.SOURCES[part]
        images, raw, targets = (archive.read(root, path) for path in (frames, baseline, labels))
        predictions = raw if isinstance(raw, list) else raw.get('rows', raw.get('records'))
        for image, result, target in zip(images, predictions, targets, strict=True):
            key, group, stamp = image['digest'], image['group'], image['stamp']
            if (key in seen or key != target['digest'] or key != result['key']
                    or result.get('stamp', stamp) != stamp or result.get('group', group) != group):
                raise ValueError('Missing, duplicate or shifted frame')
            seen.add(key)
            _read((root/folder).resolve(), dict(file=image['file'], sha256=key))
            kind, t = target['box_status'], target['t']
            if kind in ('annotated', 'multiple'):
                truth = target.get('boxes') or [target['box']]
                if t < 0 or (len(truth) > 1) != (kind == 'multiple'):
                    raise ValueError('Incorrect positive frame')
            elif kind in ('pre_onset', 'missing_annotation', 'omitted'):
                if kind == 'pre_onset' and t >= 0:
                    raise ValueError('Invalid reference clock')
                truth = []
            else:
                raise ValueError('Unrecognized label')
            pred = archive.prediction(part, result)
            secondary = aux.get(key) if part == 'timeline' else pred['yolov8s']
            decision = pair(pred['yolo11n'], secondary, result['dual'], truth)
            if (result.get('alarm', decision['alarm']) != decision['alarm']
                    or result.get('alert_or_review', result.get('review', decision['follow_up'])) != decision['follow_up']
                    or (part != 'extra' and decision['alarm'] and result['primary'] != result['dual'])):
                raise ValueError('Inconsistent alarm or dual decision')
            rows.append(dict(key=key, part=part, group=group, stamp=stamp, t=t, kind=kind, **decision))
    return rows


def first(rows, origin):
    """Return seconds from the named reference point, not from the start of the recording."""
    return min((r['t']-origin for r in rows), default=None)


def view(rows):
    rows = sorted(rows, key=lambda r: r['stamp'])
    if (not rows or len({(r['part'], r['group'], r['stamp']-r['t']) for r in rows}) != 1
            or len({r['stamp'] for r in rows}) != len(rows)):
        raise ValueError('Inconsistent camera or onset')
    labelled = [r for r in rows if r['truth']]
    t0 = first(labelled, 0)
    result = dict(part=rows[0]['part'], group=rows[0]['group'], archive_epoch=rows[0]['stamp']-rows[0]['t'],
                  first_box_t=t0, last_pre_t=max((r['t'] for r in rows if r['t'] < 0), default=None),
                  zero_sample=any(r['t'] == 0 for r in rows), last_t=rows[-1]['t'], windows={})
    for name in WINDOWS:
        origin = t0 if name == 'first_label' else 0
        if origin is None:
            result['windows'][name] = None
            continue
        limit = {'ten_minutes': 600, 'whole': math.inf}.get(name, 60)
        sample = [r for r in rows if 0 <= r['t']-origin <= limit and
                  (name != 'archive_strict' or r['t'] < 60)]
        before = [r for r in rows if r['t'] < origin]
        window = dict(origin=origin, samples=len(sample), annotated=sum(bool(r['truth']) for r in sample),
                      previous_samples=len(before), prior={})
        for method in METHODS:
            fired = [r for r in sample if r[method]]
            marked = [r for r in fired if r['truth']]
            window['prior'][method] = first([r for r in before if r[method]], origin)
            hits = dict(raw=first(fired, origin), on_label=first(marked, origin),
                        first_status=fired[0]['kind'] if fired else None)
            if method not in ('weak_only', 'review_candidate'):
                hits.update(center=first([r for r in marked if r['center']], origin),
                            localized=first([r for r in marked if r['iou'] >= .5], origin))
            window[method] = hits
        result['windows'][name] = window
    return result


def summarize(groups, window):
    windows = [g['windows'][window] for g in groups if g['windows'][window] is not None]
    out = dict(views=len(groups), sampled=sum(bool(w['samples']) for w in windows),
               with_box=sum(bool(w['annotated']) for w in windows), samples=sum(w['samples'] for w in windows),
               annotated=sum(w['annotated'] for w in windows), prior_observed=sum(bool(w['previous_samples']) for w in windows))
    for method in METHODS:
        metrics = ['raw', 'on_label'] + ([] if method in ('weak_only', 'review_candidate') else ['center','localized'])
        out[method] = dict(prior=sum(w['prior'][method] is not None for w in windows))
        for key in metrics:
            hit = [w for w in windows if w[method][key] is not None]
            out[method][key] = dict(hit=len(hit), without_prior=sum(
                bool(w['previous_samples']) and w['prior'][method] is None for w in hit),
                without_prior_follow_up=sum(bool(w['previous_samples']) and w['prior']['follow_up'] is None for w in hit))
    return out


def first_decisions(views, name):
    """Keep the first warning distinct from the best available box later in the same view."""
    windows = [v['windows'][name] for v in views if v['windows'][name] is not None]
    windows = [w for w in windows if w['samples']]
    out = dict(sampled=len(windows), sequence_review_only=0, first_alarm=0,
               review_leads_alarm_s=[], no_response=0, no_candidate=0,
               with_box_but_no_candidate=0)
    for w in windows:
        alarm, hint = w['alarm']['raw'], w['follow_up']['raw']
        if hint is None:
            out['no_response'] += 1
            if w['review_candidate']['raw'] is None:
                out['no_candidate'] += 1
                out['with_box_but_no_candidate'] += bool(w['annotated'])
        elif alarm is None:
            out['sequence_review_only'] += 1
        elif hint == alarm:
            out['first_alarm'] += 1
        else:
            out['review_leads_alarm_s'].append(alarm-hint)
    out['review_leads_alarm_s'].sort()
    for method in METHODS:
        hits = [w for w in windows if w[method]['raw'] is not None]
        out[method] = dict(first_seconds=sorted(w[method]['raw'] for w in hits),
                           first_annotated=sum(w[method]['raw'] == w[method]['on_label'] for w in hits),
                           without_any_prior=sum(bool(w['previous_samples']) and
                               w['prior']['alarm'] is None and w['prior']['review_candidate'] is None for w in hits))
        for key in ('center', 'localized'):
            if method not in ('weak_only', 'review_candidate'):
                out[method][key] = sum(w[method]['raw'] == w[method][key] for w in hits)
    return out


def run(root):
    if THRESHOLD != .5:
        raise ValueError('Different historical threshold')
    rows = load(root)
    samples = defaultdict(list)
    for r in rows:
        samples[r['part'], r['group']].append(r)
    views = [view(samples[k]) for k in sorted(samples)]
    summaries = {n: summarize(views, n) for n in WINDOWS}
    return dict(weights=[PRIMARY, SECONDARY], threshold=THRESHOLD, auxiliary_pins=list(AUX),
                pins={name:archive.PINS[name] for part in PARTS for name in archive.SOURCES[part][1:]},
                unit='camera_sequence', independent_fire_count=None, verified_onset=None, delivery_latency=None,
                labels=dict(Counter(r['kind'] for r in rows)), frames_sha=archive.digest(rows),
                summaries=summaries, views=views), rows


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    report, frames = run(args.root)
    folder = args.root/'告警时刻复核'
    folder.mkdir(mode=0o700, exist_ok=True)
    freeze(folder/'frames.json', frames)
    freeze(folder/'audit.json', report)
    pin = sha256((folder/'audit.json').read_bytes()).hexdigest()
    freeze(folder/'first.json', dict(audit=pin, windows={k:first_decisions(report['views'], k) for k in WINDOWS}))
    print('views', len(report['views']), 'frames', len(frames), 'audit', pin)
