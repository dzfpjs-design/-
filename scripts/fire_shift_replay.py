"""Paired offline replay of additional fixed-view checks on development scenes only."""
from __future__ import annotations

from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import cv2

from generic_agents import smoke_fixed_view as fixed, smoke_detector, smoke_sequence, smoke_triage
from generic_agents.smoke_sequence import SmokeFrame
from scripts import fire_shift_match as match, fire_shift_packets as packets
from scripts import fire_cite_score as cite, fire_cite_review, fire_tube_boxes
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

BOXES = '6a9bb5a32a9c86b8678b3343ffcc5f6cae91049874b152702441908ae74abd57'
LABELS = 'e5eec1f399a24c816c5ff9584e499ca6a533ba4242426586f89b0a3ed6613ac7'
ARMS = ('primary', 'existing', 'additional')
OFFLINE = dict(training=False, acceptance=False, field_evidence=False)
POLICY = dict(history=32, min_time=2, max_time=180, max_break=120,
              floor=.2, threshold=.5, negative_warmup=3, arms=ARMS)


def freeze(raw, boxes, dest):
    packets.private(dest)
    tables = packets.corpus(raw)
    index = verified_json(boxes/'boxes-index.json', BOXES)
    check(index['plan'] == packets.freeze(tables, boxes) and
          index['views'].keys() == tables.keys(), 'Missing boxes')
    study = verified_json(raw/'comparison.json', fire_tube_boxes.LEGACY)
    retained = {row['key'] for row in study['records'] if row['retained']}
    plan = dict(boxes=BOXES, labels=LABELS, policy=POLICY, sorted_views=sorted(tables),
                retained=sorted(retained.intersection(tables)), **OFFLINE,
                code={p.name:digest(p.read_bytes()) for p in
                      [Path(__file__), *(Path(mod.__file__) for mod in (
                          match, packets, fixed, smoke_detector, smoke_sequence, smoke_triage, cite))]})
    publish(dest/'replay-plan.json', plan)
    return digest((dest/'replay-plan.json').read_bytes()), tables, index, plan


def eligible(current, history):
    """Retain full-frame duplicate vetoes, including low-score images; never bridge a gap."""
    now = current.observation
    if not now.view_id.strip():
        return []
    active = []
    for pair in reversed(history):
        prior = pair[0]
        old = prior.observation
        if (now.scope_id, now.source_id, now.view_id) != (old.scope_id, old.source_id, old.view_id):
            return []
        age = (now.captured_at-old.captured_at).total_seconds()
        if age > POLICY['max_time']:
            break
        if (age <= 0 or old.frame_id == now.frame_id or
                current.pixels_sha256 == prior.pixels_sha256):
            return []
        active.append((age, pair))
    ids = Counter(p[0].observation.frame_id for _, p in active)
    times = Counter(age for age, _ in active)
    last = 0
    out = []
    for age, pair in active:
        if age < last or age-last > POLICY['max_break']:
            break
        if age >= POLICY['min_time'] and times[age] == 1 and ids[pair[0].observation.frame_id] == 1:
            out.append(pair)
        last = age
    return out


def compare(view, terrain, history, vote):
    now = view.observation
    original = fixed.comparable_views(view, [p[0] for p in history])
    verdict = smoke_detector._judge(now, tuple(p.observation for p in original), .5)
    check(verdict['alarm'] == vote['yolo11n']['response'] and
          verdict['follow_up'] == vote['temporal']['response'] and
          verdict['follow_up_box'] == vote['temporal']['box'], 'Different baseline')
    rescued, first = 0, None
    for previous, pixels in eligible(view, history):
        if previous in original:
            continue
        delta = match.estimate(terrain, pixels)
        if delta is None:
            continue
        rescued += 1
        if (not verdict['follow_up'] and first is None and
                match.supplemental(now, previous.observation, delta)):
            first = dict(previous=previous.observation.frame_id, current=now.frame_id,
                         seconds=(now.captured_at-previous.observation.captured_at).total_seconds(),
                         prior_box=previous.observation.box, box=now.box, shift=asdict(delta))
    return dict(original=len(original), rescued=rescued, added=first)


def observe(raw, table, rows):
    cv2.setNumThreads(1)
    record, refs, votes = table
    detections = {r['i']:r for r in rows}
    history = deque(maxlen=POLICY['history'])
    result = []
    for i, (ref, frame, vote) in enumerate(zip(refs, record['frames'], votes, strict=True)):
        obs = detections.get(i, {})
        image = packets.decode(raw, ref)
        item = SmokeFrame('offline', record['camera'], record['camera'], ref['sha256'],
                          datetime.fromtimestamp(frame['epoch'], timezone.utc),
                          vote['yolo11n']['score'], obs.get('box'),
                          vote['temporal']['secondary'], obs.get('second_box'))
        # The prior and current raw frame stay unchanged. Only follow_up uses projected boxes.
        view = fixed.camera_view(item, image)
        terrain = match.prepare(image)
        result.append(compare(view, terrain, history, vote))
        history.append((view, terrain))
    return result


def worker(task):
    raw, boxes, dest, plan, index, key, table = task
    path = dest/(key+'.json')
    marker = path.with_suffix('.sha256')
    if not marker.exists():
        packet = verified_json(boxes/path.name, index['views'][key])
        rows = packets.verify(packet, index['plan'], key, table[2])
        observations = observe(raw, table, rows)
        publish(path, dict(plan=plan, key=key, frames=observations, **OFFLINE))
        publish(marker, digest(path.read_bytes()))
    expected = json.loads(marker.read_bytes())
    entry = verified_json(path, expected)
    check(entry['plan'] == plan and entry['key'] == key and
          len(entry['frames']) == len(table[2]), 'Incomplete replay')
    return key, expected


def replay(raw, boxes, dest, pin, tables, index, workers):
    check(1 <= workers <= 6, 'Worker count')
    tasks = [(raw, boxes, dest, pin, index, k, t) for k, t in tables.items()]
    results = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for key, expected in pool.map(worker, tasks):
            results[key] = expected
            if len(results) % 10 == 0:
                print('verified', len(results), flush=True)
    publish(dest/'replay-index.json', dict(plan=pin, views=results, **OFFLINE))
    print('index', digest((dest/'replay-index.json').read_bytes()))


def evaluate(table, output, labels):
    from scripts.fire_cite_localize import locate

    rec, refs, votes = table
    times = [f['epoch'] for f in rec['frames']]
    primary, old, new = [], [], []
    changes = []
    for t, obs, v in zip(times, output, votes, strict=True):
        primary.append(v['yolo11n']['response'])
        old.append(v['temporal']['response'])
        new.append(old[-1] or bool(obs['added']))
        if obs['added']:
            check(not old[-1] and obs['added']['current'] == v['sha256'], 'Inconsistent addition')
            changes.append(t)
    row = dict(changes=changes, split=rec['split'], role=rec['role'],
               regained=sum(not o['original'] and bool(o['rescued']) for o in output))
    for arm, flags in zip(ARMS, (primary, old, new), strict=True):
        if rec['role'] == 'no_smoke':
            row[arm] = cite.negative(times, flags, POLICY['negative_warmup'])
        else:
            row[arm] = cite.onset(times, flags, rec['human'])
    if rec['role'] == 'onset':
        start = rec['human']['R']
        pos = times.index(start)
        row.update(first=start, window=[dict(t=t-start, base=f['original'], extra=f['rescued'])
                                       for t, f in zip(times, output, strict=True)
                                       if start <= t <= min(start+180, rec['human']['group_last'])])
        if labels and labels['R']['ref']:
            label = labels['R']
            check(label['file'] == refs[pos]['file'], 'Mismatched spatial label')
            row['location'] = {}
            for arm, flags in zip(ARMS, (primary, old, new), strict=True):
                box = votes[pos]['temporal']['box']
                if arm == 'additional' and output[pos]['added']:
                    box = output[pos]['added']['box']
                hit = locate(flags[pos], box, label['ref'])
                row['location'][arm] = dict(trigger=flags[pos], aligned=bool(hit and hit['aligned']))
    return row


def totals(rows):
    onset = [r for r in rows if r['role']=='onset']
    controls = [r for r in rows if r['role']=='no_smoke']
    spatial = [r for r in onset if 'location' in r]
    report = dict(views=len(onset), controls=len(controls), annotated=len(spatial),
                  first_regained=sum(not r['window'][0]['base'] and bool(r['window'][0]['extra'])
                                     for r in onset))
    for arm in ARMS:
        report[arm] = dict(
            **{metric:sum(r[arm][metric] for r in onset)
               for metric in ('by_R60','clean_R60','clean_L60','early','ambiguous')},
            **{metric:sum(r['location'][arm][metric] for r in spatial)
               for metric in ('trigger','aligned')},
            seconds=sum(r[arm]['paired_s'] for r in controls),
            triggers=sum(len(r[arm]['triggers']) for r in controls),
            episodes=sum(len(r[arm]['episodes']) for r in controls))
    return report


def summary(raw, dest, pin, tables, plan, result):
    index = verified_json(dest/'replay-index.json', result)
    check(index['plan'] == pin and index['views'].keys() == tables.keys(), 'Unexpected replay')
    labels = fire_cite_review.spatial_evidence(raw, LABELS)
    report = {}
    for k, table in tables.items():
        item = verified_json(dest/(k+'.json'), index['views'][k])
        check(item['plan'] == pin and item['key'] == k, 'Changed replay')
        report[k] = evaluate(table, item['frames'], labels.get(k))
    retained = [report[k] for k in plan['retained']]
    groups = {'retained': totals(retained), 'all_open_train_val': totals(report.values())}
    for split in ('train','val'):
        groups[split] = totals([r for r in retained if r['split']==split])
    publish(dest/'replay-summary.json', dict(index=result, groups=groups, records=report, **OFFLINE))
    print('summary', digest((dest/'replay-summary.json').read_bytes()))


def main(raw, boxes, dest, mode, *pins):
    pin, tables, index, plan = freeze(raw, boxes, dest)
    if mode == 'plan' and not pins:
        print('plan', pin)
        return
    check(len(pins)==2 and pins[0] == pin, 'Expected frozen plan and workers or result digest')
    if mode == 'replay':
        replay(raw, boxes, dest, pin, tables, index, int(pins[1]))
    elif mode == 'summary':
        summary(raw, dest, pin, tables, plan, pins[1])
    else:
        raise ValueError('Expected plan, replay or summary')


if __name__ == '__main__':
    main(*map(Path,sys.argv[1:4]), *sys.argv[4:])
