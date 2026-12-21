"""Evaluate top-one localization and earlier prompts separately. No model publishing."""
from pathlib import Path
import sys

import numpy as np

from scripts import fire_cite_score as cite, fire_early_specialist as trial
from scripts import fire_shift_locations as places, fire_shift_packets as packets
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_opening_burden import weak


def decision(row, proposal, extra, second_box=None):
    """Additional cues can only fill an empty slot. Never move a previous alarm."""
    signals = cite.decisions(row, .5)
    old = signals['temporal']
    top = proposal[0] if proposal else None
    region = top[1] if top and top[0]>=.5 else None
    baseline = row['temporal']['box']
    check(old == bool(baseline) and not (old and extra), 'Missing or overwritten prior cue')
    permitted = weak(row['yolo11n']['score'], row['temporal']['secondary'])
    return {
        'yolo11n':(signals['yolo11n'], row['yolo11n']['box']),
        'yolov8s':(signals['yolov8s'], second_box if signals['yolov8s'] else None),
        'temporal':(old, baseline),
        'smokeynet':(signals['smokeynet'], (row['smokeynet'] or {}).get('box')),
        'terrain':(old or bool(extra), baseline or (extra and extra['box'])),
        'raccoon':(bool(region), region),
        'full':(old or bool(region), baseline or region),
        'assisted':(old or bool(region and permitted), baseline or (region if permitted else None)),
    }


def result(times, flags, human, at=None, box=None, refs=()):
    if not human:
        info = cite.negative(times, flags, warmup=3)
        return dict(seconds=info['paired_s'], prompts=len(info['triggers']),
                    missing=info['unavailable'], episodes=len(info['episodes']))
    timing = cite.onset(times, flags, human)
    has_location = flags[at] is not None and bool(refs)
    iou = places.overlap(box, refs)
    aligned = bool(iou is not None and iou >= .50)
    return dict(missing_first=flags[at] is None, missing_prior=timing['prior_unavailable'],
                triggered=bool(flags[at]), before_L=timing['early'], by_R60=timing['by_R60'],
                observed_clean_R60=timing['clean_R60'], observed_clean_L60=timing['clean_L60'],
                known=has_location, aligned=aligned, iou=iou, short=human['R']-human['L']<=60,
                aligned_without_previous=aligned and timing['clean_R60'],
                clean_timed_position=aligned and timing['clean_L60'] and not timing['prior_unavailable'])


def tally(rows):
    summary = {}
    positives = [r for r in rows if r['role']=='onset']
    controls = [r for r in rows if r['role']=='no_smoke']
    common = [r for r in positives if all(r['methods'][m]['known'] for m in trial.METHODS)]
    for name in trial.METHODS:
        def count(items, attr):
            return sum(r['methods'][name][attr] for r in items)
        summary[name] = dict(
            **{k:count(positives,k) for k in ('triggered','known','aligned','missing_first','before_L',
                 'by_R60','observed_clean_R60','observed_clean_L60','missing_prior',
                 'aligned_without_previous','clean_timed_position')},
            **{k:count(controls,k) for k in ('seconds','episodes','prompts','missing')},
            matched=count(common,'aligned'))
    return dict(onset=len(positives), controls=len(controls), common=len(common),
                short=sum(r['methods']['temporal']['short'] for r in positives), methods=summary)


def run(raw, base, pin):
    dest = base/'早期对比'
    manifest, tables, selected = trial.prepare(raw, base/'时序', dest)
    index = verified_json(dest/'expert-index.json', pin)
    check(index['plan']==manifest and index['views'].keys()==tables.keys(), 'Incomplete detections')
    info = verified_json(base/'烟羽位置/location-summary.json', trial.SPATIAL)
    refs = {r['key']:r for r in info['rows'] if r['first'] and r['retained']}
    check(len(refs)==109, 'First-visible references missing')
    previous = verified_json(base/'时序/replay-summary.json', places.SUMMARY)
    replay = verified_json(base/'时序/replay-index.json', previous['index'])
    packets.init()
    cases, durations = {}, []
    for key,(rec, images, votes) in tables.items():
        indices = selected[key]
        cache = verified_json(dest/(key+'.json'), index['views'][key])
        outputs = trial.validate(cache, key, manifest, [images[i] for i in indices])
        updates = verified_json(base/'时序'/(key+'.json'), replay['views'][key])['frames']
        times, comparisons = [], []
        human = rec['human'] if rec['role']=='onset' else None
        at, regions = None, ()
        for i, proposal in zip(indices, outputs, strict=True):
            t = rec['frames'][i]['epoch']
            reference = None
            if human and t == human['R']:
                check(t == refs[key]['time'], 'Reference time mismatch')
                at, regions = len(times), refs[key]['references']
                score, reference = packets.detector.secondary(packets.decode(raw,images[i]))
                check(score == votes[i]['temporal']['secondary'], 'Different second detector')
            row = decision(votes[i], proposal['boxes'], updates[i]['added'], reference)
            times.append(t)
            comparisons.append(row)
            durations.append(proposal['ms'])
        check(not human or at is not None, 'Incomplete first-visible sequence')
        methods = {}
        for m in trial.METHODS:
            flags = [v[m][0] for v in comparisons]
            box = None if at is None else comparisons[at][m][1]
            methods[m] = result(times, flags, human, at, box, regions)
        cases[key] = dict(role=rec['role'], split=rec['split'], methods=methods,
                          first_boxes=None if at is None else comparisons[at])
        if human:
            for name, old in [('temporal','existing'),('terrain','additional')]:
                for here, there in [('by_R60','by_R60'),('observed_clean_L60','clean_L60')]:
                    check(methods[name][here] == previous['records'][key][old][there],
                          'Changed time rule')
    groups = {s:tally([r for r in cases.values() if s=='all' or r['split']==s])
              for s in ('all','train','val')}
    check(groups['all']['methods']['temporal']['aligned']==info['summary']['first']['aligned']['existing']
          and groups['all']['methods']['terrain']['aligned']==info['summary']['first']['aligned']['additional'],
          'Changed location rule')
    report = dict(results=cases, groups=groups, photos=len(durations),
                  inference_ms=[round(float(x),2) for x in np.percentile(durations,(50,95))],
                  index=pin, code=digest(Path(__file__).read_bytes()), **trial.OFFLINE)
    publish(dest/'expert-summary.json', report)
    print('summary', digest((dest/'expert-summary.json').read_bytes()))


if __name__ == '__main__':
    run(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
