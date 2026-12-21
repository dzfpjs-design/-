"""First usable location by camera and plausible CVAT offset. Offline diagnostics stay separate."""
from __future__ import annotations

from collections import Counter
from math import ceil, isfinite
from pathlib import Path
import sys

from generic_agents.fire_visibility import picture_issue
from generic_agents.fire_watch_focus import compact, location, review_cue
from generic_agents.smoke_sequence import _box
from scripts import fire_watch_backfill as backfill, fire_watch_timed as watch
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

TIMED = ('primary', 'secondary', 'temporal', 'existing', 'rapid_queued', 'with_review')
OFFLINE = ('rapid_all', 'lost_to_capacity', 'eligible_missed', 'best_primary', 'best_secondary')


def reason(r):
    """Only frame-level checks. Workbench authorization, provenance and sampling still apply."""
    if not watch.qualifies(r):
        return 'not_requested'
    if r['category']!='weak':
        return 'not_weak'
    if (r.get('visibility')!='detail' or picture_issue(r) or
            r.get('observation_issue') not in (None,'single_frame') or
            any(r.get(k) for k in ('learned','signal_missing','view_changed','comparison_failed','adjacent'))):
        return 'quality'
    if location(r,.5) or review_cue(dict(r,threshold=.5)):
        return 'already_located'
    if not any(r[score]>=cut and compact(r.get(key)) for score,cut,key in
               [('smoke_probability',.2,'box'), ('secondary_score',.5,'secondary_box')]):
        return 'no_small_box'
    return 'candidate'


def paths(item, box):
    r, s = item['result'],item['review']
    temporal = r.get('temporal_review')
    old = offers_at(item)
    queued = s['box']
    if s['state'] in ('empty','located','unavailable'):
        check(isfinite(s['total_ms']) and s['total_ms']>=item['latency_ms'], 'Invalid completion time')
    allowed = reason(r)=='candidate' and watch.screen(r,box)=='agreed'
    return dict(primary=r['box'] if r['alarm'] else None,
                secondary=r['secondary_box'] if r['secondary_score']>=.5 else None,
                temporal=temporal and temporal['box'], existing=old,
                rapid_queued=queued, with_review=old or (queued if allowed else None),
                rapid_all=box, lost_to_capacity=box if s['state']=='saturated' else None,
                eligible_missed=box if not queued and allowed else None,
                best_primary=r['box'], best_secondary=r['secondary_box'])


def measure(frames, rows, offers, delta, name):
    samples = [(f['t_ms'],f['labels'][delta],row,options[name])
               for f,row,options in zip(frames,rows,offers,strict=True)]
    onset = next((t for t,labels,_,_ in samples if labels),None)
    # All labels absent is unknown exposure. No fire or false-alarm denominator.
    if onset is None:
        return None
    matches, finished = [],[]
    early = 0
    for t,labels,row,box in samples:
        if not box:
            continue
        if t < onset:
            early += 1
        if not any(iou(box,mark['box'])>=.5 for mark in labels):
            continue
        matches.append(t-onset)
        if name in TIMED:
            supplemental = name=='rapid_queued' or (name=='with_review' and not offers_at(row))
            duration = row['review']['total_ms'] if supplemental else row['latency_ms']
            check(isfinite(duration) and duration >= 0,'Invalid delay')
            finished.append(t-onset+duration)
    first = min(matches,default=None)
    ready = min(finished,default=None)
    return dict(reference_ms=onset, matches=len(matches), first_ms=first,
                sampled_minute=first is not None and first<=60000, before=early,
                ready_ms=ready, ready_minute=None if name in OFFLINE else ready is not None and ready<=60000)


def offers_at(row):
    r = row['result']
    return location(r,.5,r.get('temporal_review')) or review_cue(dict(r,threshold=.5))


def analyze(clip, rows, boxes):
    frames = clip['frames']
    offers = [paths(r,b) for r,b in zip(rows,boxes,strict=True)]
    check(len(frames)==len(rows),'Missing camera result')
    matrix = {}
    for name in TIMED+OFFLINE:
        cases = [measure(frames,rows,offers,d,name) for d in range(clip['delta']+1)]
        check(all(c is None for c in cases) or all(c is not None for c in cases),
              'Mixed clip designation')
        matrix[name] = dict(frames=sum(bool(x[name]) for x in offers), offsets=cases)
    return dict(matrix=matrix, kind=clip['kind'], frames=len(rows),
                queue=Counter(x['review']['state'] for x in rows),
                screen=Counter(reason(x['result']) for x in rows),
                skipped=Counter(reason(x['result']) for x in rows if x['review']['state']=='saturated'),
                alarms=sum(x['result']['alarm'] for x in rows),
                primary_peak=max(x['result']['smoke_probability'] for x in rows),
                secondary_peak=max(x['result']['secondary_score'] for x in rows))


def collect(series):
    totals = {}
    for name in TIMED+OFFLINE:
        decisions = [item['matrix'][name] for item in series]
        known = [d['offsets'] for d in decisions if d['offsets'][0] is not None]
        group = dict(frames=sum(d['frames'] for d in decisions), annotated=len(known))
        if known:
            for metric in ('matches','any','sampled_minute','no_early','ready_minute'):
                if metric=='ready_minute' and name in OFFLINE:
                    continue
                counts = [[int(c['matches']>0 if metric=='any' else
                               c['sampled_minute'] and not c['before'] if metric=='no_early' else c[metric])
                           for c in cases] for cases in known]
                group[metric] = [sum(map(min,counts)),sum(map(max,counts))]
        totals[name] = group
    return dict(paths=totals, frames=sum(x['frames'] for x in series),
                alarms=sum(x['alarms'] for x in series),
                **{k:sum((x[k] for x in series), Counter()) for k in ('queue','skipped','screen')})


def recover(frames, rows, report):
    deferred = [f['sha256'] for f,row in zip(frames,rows,strict=True)
                if row['review']['state'] not in ('located','empty')]
    check(report['photos']==deferred and len(deferred)==len(report['boxes']),'Incomplete diagnostic run')
    extras = iter(report['boxes'])
    boxes = [row['review']['box'] if row['review']['state'] in ('located','empty') else next(extras)
             for row in rows]
    check(all(b is None or _box(b) is not None for b in boxes),'Bad diagnostic coordinates')
    return boxes


def latency(outputs):
    def quantiles(data):
        values = sorted(data)
        return dict(n=len(values),p95_ms=values[ceil(.95*len(values))-1],max_ms=values[-1]) if values else None

    rows = [r for group in outputs.values() for r in group]
    return dict(main=quantiles(r['latency_ms'] for r in rows),
                wait=quantiles(r['review']['wait_ms'] for r in rows if 'wait_ms' in r['review']),
                review=quantiles(r['review']['total_ms'] for r in rows if 'total_ms' in r['review']))


def score(root,timed,out,source,replay,extra):
    clips,outputs = backfill.restore(root,timed,source,replay)
    manifest = verified_json(out/'index.json',extra)
    plan = verified_json(out/'plan.json',manifest['plan'])
    check(plan['source']==source and plan['playback']==replay and plan['model']==watch.rapid.REVISION
          and plan['clock'] is False and set(manifest['reports'])==set(clips)
          and all(o[k] is False for o in (plan,manifest) for k in watch.OFFLINE),'Invalid backfill')
    records = {}
    for key,clip in clips.items():
        packet = verified_json(out/(key+'.json'),manifest['reports'][key])
        check(packet['plan']==manifest['plan'] and packet['key']==key and
              all(packet[k] is False for k in watch.OFFLINE),'Swapped report')
        rows = outputs[key]
        boxes = recover(clip['frames'],rows,packet)
        records[key] = analyze(clip,rows,boxes)
    totals = {k:collect([v for v in records.values() if v['kind']==k]) for k in sorted({v['kind'] for v in records.values()})}
    result = dict(records=records, totals=totals, latency=latency(outputs), source=source, replay=replay,
                  backfill=extra, scoring=digest(Path(__file__).read_bytes()), **watch.OFFLINE)
    publish(out/'audit.json',result)
    print('score',digest((out/'audit.json').read_bytes()))


if __name__=='__main__':
    a,b,c,*pins = sys.argv[1:]
    score(Path(a),Path(b),Path(c),*pins)
