"""Cross-incident history challenge on already-open train/val views only."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from itertools import combinations
from pathlib import Path
import sys

import cv2
import numpy as np

from generic_agents import smoke_fixed_view as fixed
from generic_agents.smoke_sequence import SmokeFrame
from scripts import fire_cite_score as cite, fire_tube_boxes as photos
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

JOINS = 'f2d1bb8cf0a1d05fce0b8753752cae246fe719d70250a60d5a99990ac7d815af'
POLICY = dict(split=['train', 'val'], history_frames=32, seconds=180, short=60,
              old=['L', 'R'], start='R', reject_issues=True, association='candidate',
              permitted_gap=120, collapse=120, warmup=3, acceptance=False, field_evidence=False)


def pairs(views):
    """Select all earlier distinct events and freeze one latest reference per target."""
    out = []
    for a, b in combinations(sorted(views, key=lambda k: (views[k]['R'], k)), 2):
        earlier, target = views[a], views[b]
        if (earlier['camera'] != target['camera'] or earlier['id'] == target['id']
                or earlier['R'] >= target['start']):
            continue
        out.append(dict(previous=a, target=b))
    latest = {p['target']:p['previous'] for p in out}
    return [p | dict(latest=p['previous']==latest[p['target']]) for p in out]


def select(records, overlap, joins):
    views, controls = {}, []
    conflicts = {n for group in overlap['quarantined'] for n in group['same_camera_epochs']}
    for key, row in sorted(records.items()):
        if row['split'] not in POLICY['split']:
            continue
        name = row['name']
        if row['role'] == 'no_smoke':
            if name in overlap['remaining']:
                controls.append(key)
            continue
        if name not in joins or name in conflicts or joins[name]['issues']:
            continue
        link = joins[name]
        check(row['role'] == 'onset' and row['camera'] == link['camera'] and link['id'],
              'Changed identity')
        times = [v['epoch'] for v in row['frames']]
        check(times == sorted(set(times)), 'Broken acquisition clock')
        human = row['human']
        views[key] = dict(camera=row['camera'], id=link['id'], start=times[0],
                          L=human['L'], R=human['R'], end=human['group_last'])
    return dict(views=views, controls=controls, pairs=pairs(views))


def freeze(raw, previous, dest):
    # No prediction feedback in assignment. The frozen join contains metadata only.
    assignment = verified_json(previous/'joins.json', JOINS)
    clock, images, overlap = cite.validate_sources(raw)
    chosen = select(clock, overlap, assignment['views'])
    recipe = dict(policy=POLICY, joins=JOINS, clock=cite.CLOCK, images=cite.FRAMES,
                  legacy=photos.LEGACY, inference=cite.RUN, overlap=cite.OVERLAP,
                  cv=cv2.__version__, numpy=np.__version__,
                  programs={p.name:digest(p.read_bytes()) for p in map(Path, (
                      __file__, fixed.__file__, cite.__file__, photos.__file__))}, **chosen)
    publish(dest/'prior-plan.json', recipe)
    return digest((dest/'prior-plan.json').read_bytes()), clock, images


def probe(current, earlier, local):
    """Apply deployed same-background and temporal gates to unmodified sensor times."""
    clean = fixed.comparable_views(current, local)
    baseline = [v.observation.frame_id for v in clean]
    row = dict(local=len(clean))
    for label, old in earlier.items():
        extra = ([old] + local)[-POLICY['history_frames']:]
        actual = [v.observation.frame_id for v in fixed.comparable_views(current, extra)]
        row[label] = dict(visual=fixed.same_background(current, old),
                          carried=old.observation.frame_id in actual,
                          support_changed=actual != baseline)
    return row


def compare(plan, read, records, pair):
    prior, target = pair['previous'], pair['target']
    a, b = (plan['views'][k] for k in (prior, target))
    times = [v['epoch'] for v in records[target]['frames']]
    earlier = {k:read(prior,a[k]) for k in POLICY['old']}
    evidence = []
    for index, t in enumerate(times):
        if not b['R'] <= t <= min(b['end'], b['R']+POLICY['seconds']):
            continue
        local = [read(target, s) for s in times[max(0,index-32):index] if t-s<=POLICY['seconds']]
        evidence.append(dict(elapsed=t-b['R'], **probe(read(target,t), earlier, local)))
    check(evidence and evidence[0]['elapsed'] == 0, 'Missing first smoke')
    return dict(**pair, elapsed=b['R']-a['R'], samples=evidence)


def arm(stamps, hits, human):
    first = next((s for s,v in zip(stamps,hits,strict=True) if v), None)
    base = cite.onset(stamps,hits,human)
    return dict(first=first, before_R=first is not None and first<human['R'],
                before_L=first is not None and first<=human['L'],
                by_R60=base['by_R60'], clean_L60=base['clean_L60'])


def score(raw, out, pin, records, images):
    plan = verified_json(out/'prior-plan.json', pin)
    old = verified_json(raw/'comparison.json', photos.LEGACY)
    index = verified_json(raw/'replay/index.json', old['predictions'])
    recipe = verified_json(raw/'replay/plan.json', cite.RUN)
    check(index['run']==cite.RUN and recipe['policy']==cite.replay.PLAN, 'Different prediction plan')
    want = {p[k] for p in plan['pairs'] for k in ('previous','target')} | set(plan['controls'])
    targets = sorted({p['target'] for p in plan['pairs']})
    tables, votes, control = {}, {}, {}
    for key in sorted(want):
        record, item = records[key], images[key]
        check(record['split'] in POLICY['split'] and
              all(s.startswith('pyronear2025/data/'+record['split']+'/') for s in item['source']),
              'Outside development material')
        times = [f['epoch'] for f in record['frames']]
        frozen = cite.packet(raw/'replay', key, item, cite.RUN, index['views'][key])
        check(times==sorted(set(times)), 'Output clock not monotone')
        tables[key] = {}
        for stamp, ref, vote in zip(times, item['frames'], frozen, strict=True):
            check(ref['sha256']==vote['sha256'] and vote['epoch']==stamp-times[0], 'Shifted exposure')
            tables[key][stamp] = (ref, vote['yolo11n']['score'])
        results = [cite.decisions(f, recipe['recipe']['thresholds'][1]) for f in frozen]
        for name in ('yolo11n', 'temporal'):
            flags = [v[name] for v in results]
            if key in plan['controls']:
                neg = cite.negative(times,flags,warmup=POLICY['warmup'])
                control.setdefault(key,{})[name] = dict(seconds=neg['paired_s'], episodes=len(neg['episodes']),
                                                       triggers=len(neg['triggers']))
            elif key in targets:
                votes.setdefault(key,{})[name] = arm(times,flags,record['human'])

    @lru_cache(maxsize=512)
    def read(key, t):
        camera = records[key]['camera']
        ref, score = tables[key][t]
        data = photos.read(raw,dict(file=ref['file'],sha=ref['sha256']))
        decoded = cv2.imdecode(np.frombuffer(data,np.uint8), cv2.IMREAD_COLOR)
        check(decoded is not None, 'Missing photograph')
        # Only geometry, identity and time are read by these two matching methods.
        frame = SmokeFrame('offline',camera,camera,ref['sha256'],datetime.fromtimestamp(t,timezone.utc),score)
        return fixed.camera_view(frame,decoded)

    matches = [compare(plan,read,records,p) for p in plan['pairs']]
    payload = dict(plan=pin, matches=matches, views=votes, controls=control, photos=read.cache_info().misses,
                   field_evidence=False, acceptance=False, training=False)
    publish(out/'prior-observations.json',payload)
    return digest((out/'prior-observations.json').read_bytes())


def summary(plan, packet):
    views = packet['views']
    matches = packet['matches']
    latest = [p for p in matches if p['latest']]
    def counts(pairs):
        first = [p['samples'][0] for p in pairs]
        samples = [t for p in pairs for t in p['samples']]
        return dict(pairs=len(first), current_views=len({p['target'] for p in pairs}),
                    events=len({plan['views'][p['target']]['id'] for p in pairs}),
                    cameras=len({plan['views'][p['target']]['camera'] for p in pairs}),
                    age_min=min(p['elapsed'] for p in pairs), local_R=sum(bool(t['local']) for t in first),
                    local_recovered=sum(not p['samples'][0]['local'] and any(t['local'] for t in p['samples'][1:])
                                        for p in pairs),
                    samples=len(samples), **{k:dict(
                        matches_at_R=sum(t[k]['visual'] for t in first),
                        visual=sum(t[k]['visual'] for t in samples),
                        carried=sum(t[k]['carried'] for t in samples),
                        changed=sum(t[k]['support_changed'] for t in samples)) for k in ('L','R')})
    result = dict(pairs=counts(matches), latest=counts(latest))
    by_event = defaultdict(list)
    for key in views:
        by_event[plan['views'][key]['id']].append(key)
    for name in ('yolo11n','temporal'):
        positive = Counter()
        for row in views.values():
            positive.update({k:int(v) for k,v in row[name].items() if k!='first'})
        negative = Counter()
        for row in packet['controls'].values():
            negative.update(row[name])
        result[name] = dict(later_views=dict(positive), controls=dict(negative),
                            earlier_than_R_any_view=sum(any(views[k][name]['before_R'] for k in keys)
                                                       for keys in by_event.values()))
    return result


if __name__ == '__main__':
    cv2.setNumThreads(1)
    raw, prior, dest = map(Path,sys.argv[1:4])
    mode, *args = sys.argv[4:]
    dest.mkdir(mode=0o700,exist_ok=True)
    check(not dest.is_symlink() and not dest.stat().st_mode & 0o077, 'Private folder required')
    pin, clock, images = freeze(raw,prior,dest)
    if mode=='plan':
        print('plan',pin)
    elif mode=='score' and args==[pin]:
        print('observations',score(raw,dest,pin,clock,images))
    elif mode=='summary' and len(args)==2 and args[0]==pin:
        actual = verified_json(dest/'prior-observations.json',args[1])
        check(actual['plan']==pin, 'Different plan')
        report = summary(verified_json(dest/'prior-plan.json',pin),actual)
        publish(dest/'prior-summary.json',dict(observations=args[1],summary=report,
                                               acceptance=False,field_evidence=False))
        print(report)
    else:
        raise ValueError('Expected plan, score PLAN, or summary PLAN OBSERVATIONS')
