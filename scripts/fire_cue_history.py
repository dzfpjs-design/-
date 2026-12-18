"""Retrospective display coordinates only. Never issue, change or silence an alarm."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from generic_agents.smoke_sequence import _box, _unit
from generic_agents.fire_watch_focus import review_cue
from scripts import fire_auxiliary_score as score, fire_weak_agreement as prior
from scripts.fire_onset import fingerprint, read, require
from scripts.fire_onset_rank import iou

HOME = '烟羽同位置复测/历史核对'
WEAK = 'e7e096fc455cb9e17a0c00b2b7ea097aa2fdf99ab129c01503d572b00602c157'
BOXES = 'bad0c3ae8f6227d385ffc6fbc4451bcb9f840297f02285728fab26cfbfc35ab7'
archive = score.archive
seal = archive.clips.maps.seal


def eligible(row):
    p, s = row['score'], row['aux'] if row['aux'] is not None else row.get('restored')
    return (not row['base'] and row['alarm'] is False and _unit(p) and _unit(s)
            and .2 <= p < .5 and .05 <= s < .5)


def cue(row, primary, secondary):
    if not eligible(row):
        return None
    s = row['aux'] if row['aux'] is not None else row['restored']
    return review_cue(dict(threshold=.5, smoke_probability=row['score'], secondary_score=s,
                           box=primary, secondary_box=secondary))


def recover(root):
    """One CPU process, for missing locations only. Do not substitute nearby scores."""
    from generic_agents.fire_compute import load_detector
    from generic_agents.smoke_detector import _decode
    source = read(root/prior.HOME/'frames.json', score.FRAMES)['rows']
    known = read(root/prior.HOME/'weak_boxes.json', WEAK)
    require(known['source'] == score.FRAMES, 'Wrong weak box source')
    folder = root/'事故核对/单次放大定位'
    original = read(folder/'coreml.json', prior.ORIGINAL)
    protocol = read(folder/'supplement.json', original['plan'])
    timing = archive.timing
    nets = [timing.PRIMARY, timing.SECONDARY]
    require(protocol['models'] == nets and protocol['original_provider'] == 'coreml'
            and original['sha'] == timing.archive.digest(original['rows']), 'Changed Core ML source')
    saved = archive.saved(root)
    net, rows, excluded = None, {}, {}
    for v in source:
        if not eligible(v):
            continue
        key = v['key']
        require(key not in rows and key not in excluded, 'Repeated observation')
        p, s = v['score'], v['aux'] if v['aux'] is not None else v['restored']
        if key in known['rows']:
            rows[key] = dict(boxes=known['rows'][key], source='sealed')
            continue
        original_a = original['rows'].get(key)
        original_b = saved.get(key) or dict(score=v.get('restored'), box=v.get('aux_box'))
        a, b = original_a and original_a['box'], original_b['box']
        x, y = original_a and original_a['score'], original_b['score']
        method = 'original'
        if a is None or b is None:
            if net is None:
                net = load_detector('cpu')
                require([net.primary.digest, net.secondary.digest] == nets, 'Different detector')
            image = _decode(archive.clips.maps.checked(root/v['file'], key))
            method = 'cpu_both' if a is None and b is None else 'cpu_part'
            if a is None:
                x, a = net.primary(image)
            if b is None:
                y, b = net.secondary(image)
        if (x, y) != (p, s) or not (_box(a) and _box(b)):
            excluded[key] = dict(part=v['part'], expected=[p,s], actual=[x,y], source=method)
        else:
            rows[key] = dict(boxes=[a,b], source=method)
    print('recovered', dict(Counter(t['source'] for t in rows.values())), 'excluded', len(excluded))
    return seal(root/HOME/'boxes.json', dict(frames=score.FRAMES, weak=WEAK, original=prior.ORIGINAL,
                                             rows=rows, excluded=excluded))


def restore(rows, packet):
    require((packet['frames'], packet['weak'], packet['original']) == (score.FRAMES, WEAK, prior.ORIGINAL),
            'Mixed references')
    expected = {r['key'] for r in rows if eligible(r)}
    kept, excluded = packet['rows'], packet['excluded']
    require(not kept.keys() & excluded.keys() and kept.keys() | excluded.keys() == expected,
            'Incomplete or duplicated candidate')
    for r in rows:
        if r['key'] in kept:
            require(not r['cue'] and not r['base'] and not r['alarm'], 'Would replace existing location')
            r['addition'] = cue(r, *kept[r['key']]['boxes'])


def counts(rows):
    """Location errors are measurable only on images with actual boxes."""
    selected = [r for r in rows if r.get('addition')]
    overlap = [max(iou(r['addition'], t) for t in r['truth']) for r in selected if r.get('truth')]
    return dict(frames=len(rows), eligible=sum(eligible(r) for r in rows), added=len(selected),
                marked=sum(bool(r.get('truth')) for r in rows), marked_added=len(overlap),
                iou50=sum(v >= .5 for v in overlap), iou10=sum(v >= .1 for v in overlap),
                without_marks=len(selected)-len(overlap))


def measures(rows):
    marked = [r for r in rows if r['truth']]
    early = [r for r in marked if 0 <= r['t'] <= 60]
    def groups(subset):
        matched = {r['group'] for r in subset if r.get('addition')
                   and any(iou(r['addition'], t) >= .5 for t in r['truth'])}
        baseline = {r['group'] for r in subset if any(iou(r['base'] or r.get('cue'), t) >= .5
                                                      for t in r['truth'])}
        return dict(marked=len({r['group'] for r in subset}), previous=len(baseline), matched=len(matched),
                    gain=len(matched-baseline))
    strata = {r['kind'] for r in rows if not r['truth']}
    return dict(all=counts(rows), early=counts(early), groups=groups(marked), early_groups=groups(early),
                unknown={kind:counts([r for r in rows if r['kind']==kind and not r['truth']])
                         for kind in sorted(strata)})


def clips(root):
    folder = root/'连续视频/跨批复核二'
    manifest = read(root/'连续视频/FIRESENSE/manifest.json', score.MOVIES)
    plan = read(folder/'plan.json', score.VIDEO_PLAN)
    require(plan['source']==score.MOVIES and plan['threshold']==.5 and
            plan['models']==[archive.timing.PRIMARY,archive.timing.SECONDARY], 'Wrong clip policy')
    packets = [(folder/(v['sha256']+'.json')).read_bytes() for v in manifest]
    require(fingerprint(''.join(map(fingerprint, packets)).encode()) == score.PACKETS, 'Changed videos')
    results = {}
    for v, data in zip(manifest, packets, strict=True):
        packet = json.loads(data)
        require(packet['plan']==score.VIDEO_PLAN and packet['key']==v['sha256'], 'Mixed video source')
        rows = packet['rows']
        require(all(a['at'] < b['at'] for a,b in zip(rows,rows[1:])), 'Misordered frames')
        selected = []
        for vframe in rows:
            if vframe['visibility'] != 'detail' or vframe['review']:
                continue
            base = dict(score=vframe['score'], aux=vframe['secondary'], alarm=vframe['alarm'], base=vframe['follow'])
            if eligible(base):
                selected.append(cue(base, vframe['box'], vframe['secondary_box']))
        results[v['file']] = dict(category=v['category'], frames=len(rows), eligible=len(selected),
                                  added=sum(bool(box) for box in selected))
    summary = {}
    for category in ('neg','pos'):
        group = [v for v in results.values() if v['category']==category]
        summary[category] = dict(clips=len(group), affected=sum(bool(v['added']) for v in group),
            **{k:sum(v[k] for v in group) for k in ('frames','eligible','added')})
    return dict(summary=summary, files=results)


def analyze(root):
    from scripts import fire_peak_results as external
    packet = read(root/HOME/'boxes.json', BOXES)
    events, days = score.join(root)
    require(score.timing(events) == read(root/prior.HOME/'score.json', prior.BASELINE)['event'],
            'Changed event baseline')
    historical = events + days
    require(len({r['key'] for r in historical})==len(historical)==12685, 'Repeated or missing history')
    restore(historical, packet)
    independent = external.join(root)
    require(len(independent)==3927, 'Changed independent volume')
    for row in independent:
        row['t'] = row['offset']  # relative to first labelled image, not first smoke
        if eligible(row):
            require(row['kind']=='weak', 'Not an existing weak cue')
            row['addition'] = cue(row, row['primary'], row['secondary'])
        if not row['truth']:
            row['kind'] = row['annotation_state']
        row['cue'] = score.auxiliary(row['aux'], row['secondary'], .5) if not row['base'] else None
    movie = clips(root)
    results = dict(history=counts(historical), events=measures(events), days=counts(days),
                   controls={part:counts([r for r in days if r['part']==part]) for part in sorted({r['part'] for r in days})},
                   independent=measures(independent), videos=movie['summary'], excluded=len(packet['excluded']))
    def locations(rows):
        return [dict(key=r['key'], box=r['addition'], group=r['group'], t=r.get('t'),
                     iou=max((iou(r['addition'], truth) for truth in r.get('truth',[])),default=None))
                for r in rows if r.get('addition')]
    pin = seal(root/HOME/'results.json', dict(summary=results, boxes=BOXES, external=external.REFERENCE,
        truth=external.MANIFEST, clips=score.PACKETS, files=movie['files'],
        historical=locations(historical), independent=locations(independent)))
    print('results', pin)
    print(json.dumps({k:v for k,v in results.items() if k!='controls'},separators=(',',':')))
    print('controls', {k:v['added'] for k,v in results['controls'].items()})


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--recover', action='store_true', help='Only restore missing historic detector boxes on CPU')
    args = cli.parse_args()
    if args.recover:
        pin = recover(args.root.resolve())
        print('boxes', pin)
        require(pin == BOXES, 'Reproduction differs from the sealed comparison')
    else:
        analyze(args.root.resolve())
