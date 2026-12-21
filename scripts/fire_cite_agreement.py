"""Check one fixed supplemental review rule against the frozen scores and the same negative streams."""
import json
import os
from pathlib import Path
import sys

from scripts import fire_cite_origins as origins, fire_cite_score as score, fire_cite_spatial as spatial
from scripts.fire_cite_archive import check
from scripts.fire_cite_review import spatial_evidence
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

POLICY = dict(baseline='temporal', additional='yolov8s_center_in_smokeynet_peak', threshold=.5,
              index=spatial.INDEX, field_evidence=False, acceptance=False, review_only=True)
REGIONS = '211dd0e642e712bac53097b0134a90f51a90ed151325045d7c94c8c071f5f78a'
ORIGINS = '7e38044e9b983d3c678a08612d984d8732195105deda381baadbf2d94e0c988b'


def eligible(row):
    return (not row['temporal']['response'] and row['temporal']['secondary'] >= POLICY['threshold']
            and row['smokeynet'] is not None and row['smokeynet']['response'])


def supplement(row, box):
    if not eligible(row) or not box or not row['smokeynet']['box']:
        return False
    a,b,c,d = box
    left,top,right,bottom = row['smokeynet']['box']
    return (0 <= a < c <= 1 and 0 <= b < d <= 1 and 0 <= left < right <= 1 and
            0 <= top < bottom <= 1 and left <= (a+c)/2 <= right and top <= (b+d)/2 <= bottom)


def packets(root):
    _, images, _ = score.validate_sources(root)
    index = verified_json(root/'replay/index.json', spatial.INDEX)
    check(index['run'] == score.RUN and index['views'].keys() == images.keys(), 'Wrong camera set')
    for key in sorted(images):
        data = images[key]
        rows = score.packet(root/'replay', key, data, score.RUN, index['views'][key])
        yield key, rows, data['frames']


def reproduce(root, output):
    """Reproduce missing geometry from the same bytes, with no human boxes, cuts or clocks."""
    import cv2
    from scripts import fire_bench as bench

    cv2.setNumThreads(1)
    cfg = json.loads((Path.home()/'.config/generic-agents/smoke-runtime.json').read_bytes())
    model = bench._Detector(cfg['GA_SMOKE_SECONDARY_ONNX'], 1024, bench.SECONDARY)
    check(POLICY['threshold'] == bench.THRESHOLD, 'Different auxiliary threshold')
    folder = output/'regions'
    folder.mkdir(mode=0o700, exist_ok=True)
    check(not output.is_symlink() and not output.stat().st_mode & 0o077 and
          not folder.is_symlink() and not folder.stat().st_mode & 0o077, 'Require private output')
    index = {}
    for key, rows, frames in packets(root):
        refs = [(f,r) for f,r in zip(frames,rows,strict=True) if eligible(r)]
        if not refs:
            continue
        cache = folder/(key+'.json')
        check(not cache.is_symlink(), 'Invalid region cache')
        if not cache.exists():
            regions = {}
            for f,r in refs:
                raw = (root/'frames'/f['file']).read_bytes()
                check(digest(raw) == f['sha256'] == r['sha256'], 'Camera pixels changed')
                value, box = model(bench._decode(raw))
                check(value == r['temporal']['secondary'], 'Auxiliary result changed')
                regions[f['file']] = box
            publish(cache, dict(policy=POLICY, regions=regions))
        saved = json.loads(cache.read_bytes())
        check(saved['policy'] == POLICY and set(saved['regions']) == {f['file'] for f,r in refs},
              'Incomplete region recovery')
        index[key] = digest(cache.read_bytes())
    publish(output/'regions.json', dict(policy=POLICY, entries=index))
    check(digest((output/'regions.json').read_bytes()) == REGIONS, 'Reproduced regions changed')
    print(REGIONS)


def workload(times, before, after):
    for old, new in zip(before, after, strict=True):
        check(type(old) is bool and type(new) is bool and (not old or new), 'Existing warning lost')
    original = score.negative(times, before)
    expanded = score.negative(times, after)
    check(expanded['paired_s'] == original['paired_s'], 'Different coverage')
    previous = set(original['triggers'])
    segments = []
    for point in expanded['triggers']:
        if not segments or point - segments[-1][-1] > 120:
            segments.append([])
        segments[-1].append(point)
    check(len(segments) == len(expanded['episodes']), 'Different merge policy')
    return dict(seconds=original['paired_s'], old=len(previous), added=len(expanded['triggers'])-len(previous),
                segments_before=len(original['episodes']), segments_after=len(segments),
                separate=sum(previous.isdisjoint(segment) for segment in segments))


def compare(root, output, pin):
    check(pin == REGIONS, 'Unrecognized region study')
    recovered = verified_json(output/'regions.json', pin)
    check(recovered['policy'] == POLICY, 'Policy changed')
    annotations = spatial_evidence(root, origins.GEOMETRY)
    provenance = verified_json(output/'origins.json', ORIGINS)['records']
    entries, _, _ = score.validate_sources(root)
    study = verified_json(root/'comparison.json', spatial.SUMMARY)
    retained = {item['key'] for item in study['records'] if item['retained']}
    timing, locations, controls, additions = {}, {}, {}, {}
    ids = set()
    for key, rows, frames in packets(root):
        boxes = {}
        if key in recovered['entries']:
            items = verified_json(output/'regions'/(key+'.json'), recovered['entries'][key])
            check(items['policy'] == POLICY, 'Stale recovered regions')
            boxes = items['regions']
            ids.add(key)
        check(set(boxes) == {f['file'] for f,r in zip(frames,rows,strict=True) if eligible(r)},
              'Incomplete supplemental geometry')
        if key not in retained:
            continue
        record = entries[key]
        times = [source['epoch'] for source in record['frames']]
        original = [r['temporal']['response'] for r in rows]
        extra = {t:boxes[f['file']] for t,f,r in zip(times,frames,rows,strict=True)
                 if supplement(r, boxes.get(f['file']))}
        expanded = [hit or t in extra for t,hit in zip(times,original,strict=True)]
        additions[key] = extra
        if record['role'] == 'no_smoke':
            controls[key] = workload(times, original, expanded)
            continue
        human = record['human']
        ref = provenance[record['name']]
        if ref['sampled'] and not ref['prior_group']:
            group = [dict(t=t, flags=(a,b)) for t,a,b in zip(times,original,expanded,strict=True)
                     if human['group_first'] <= t <= human['group_last']]
            timing[key] = {}
            for kind, at in [('camera',ref['origin']),('review',human['R'])]:
                old, new = [origins.response(group,at,i) for i in (0,1)]
                check(old == ref['methods']['temporal'][kind], 'Different baseline')
                timing[key][kind] = dict(old=old, new=new)
        if key in annotations:
            r = human['R']
            i = times.index(r)
            target = annotations[key]['R']
            check(target['file'] == frames[i]['file'], 'Misaligned frame')
            clean = score.onset(times,original,human)['clean_L60']
            check(clean == annotations[key]['clean']['temporal'], 'Changed short-pair result')
            after = score.onset(times,expanded,human)['clean_L60']
            box = rows[i]['temporal']['box'] if original[i] else None
            new_box = extra.get(r, box)
            locations[key] = dict(reference=target['ref'] is not None, clean_before=clean, clean_after=after,
                                  added=r in extra, aligned_before=iou(box, target['ref']) >= .5,
                                  aligned_after=iou(new_box, target['ref']) >= .5)

    check(ids == recovered['entries'].keys() and len(additions) == 137 and len(controls) == 11 and
          len(timing) == 120 and locations.keys() == annotations.keys(), 'Changed comparison groups')
    stats = summarize(timing, locations, controls)
    publish(output/'agreement.json', dict(policy=POLICY, origins=ORIGINS, regions=pin, additions=additions,
                                         timing=timing, controls=controls, locations=locations, summary=stats))
    return stats


def summarize(timing, locations, controls):
    def hits(group, mode):
        flags = [entry[mode] for entry in group]
        return dict(hit=sum(f['trigger'] for f in flags), prior=sum(f['prior'] for f in flags),
                    no_prior=sum(f['trigger'] and not f['prior'] for f in flags))
    stats = {}
    for kind in ('camera','review'):
        pairs = [item[kind] for item in timing.values()]
        stats[kind] = {mode:hits(pairs,mode) for mode in ('old','new')}
    known = [v for v in locations.values() if v['reference']]
    for mode in ('before','after'):
        stats[mode] = dict(clean=sum(v['clean_'+mode] for v in locations.values()),
                           aligned=sum(v['aligned_'+mode] for v in known),
                           timed_aligned=sum(v['clean_'+mode] and v['aligned_'+mode] for v in known))
    stats['new_at_R'] = sum(r['added'] for r in locations.values())
    stats['new_unverified_at_R'] = sum(r['added'] and not r['reference'] for r in locations.values())
    stats['negative'] = {k:sum(r[k] for r in controls.values()) for k in next(iter(controls.values()))}
    stats['negative']['affected'] = sum(bool(v['added']) for v in controls.values())
    return stats


def gallery(root, output, cases):
    proof = verified_json(output/'agreement.json',
                          'bfb9de1670d197cb64860b7ea294d2a39678cf65664150cf496b96f6a68ac9e6')
    check(proof['policy'] == POLICY and proof['origins'] == ORIGINS, 'Different supplemental policy')
    metadata = verified_json(root/'comparison.json', spatial.SUMMARY)
    lookup = {v['name']:v['key'] for v in metadata['records']}
    for case in cases:
        key = lookup[case['name']]
        added = proof['additions'].get(key, {})
        frames = {r['t']:r for r in case['frames']}
        if not added:
            continue
        highlights = {}
        for t, box in added.items():
            stamp = int(t)
            if stamp not in frames:
                continue
            frame = frames[stamp]
            check(frame['flags'][1:] == [True,False,True] and frame['boxes'][3],
                  'Mismatched same-image review')
            frame['extra'] = box
        if key in proof['controls'] and proof['controls'][key]['added']:
            check(len(added) == 1, 'Check warm-up timestamps')
            title = '新增一段提醒' if proof['controls'][key]['separate'] else '与原提醒合并'
            highlights['nuisance'] = [int(next(iter(added))), title]
        location = proof['locations'].get(key)
        if location and location['added']:
            title = ('缺少位置标注' if not location['reference'] else
                     '与烟框吻合' if location['aligned_after'] else '与烟框重叠不足')
            highlights['extra'] = [case['right'], title]
        if location and location['clean_before'] and not location['clean_after']:
            earlier = min(t for t,f in frames.items() if t < case['right'] and 'extra' in f)
            highlights['premature'] = [earlier, '首次人工确认前已有补查']
        timing = proof['timing'].get(key, {}).get('camera')
        if timing and not timing['old']['trigger'] and timing['new']['trigger']:
            start = case['origins']['origin']
            stamp = min(t for t,f in frames.items() if start <= t <= start + 60 and 'extra' in f)
            highlights['source'] = [stamp, '原站见烟后 '+str(stamp-start)+' 秒']
        if highlights:
            case['extra'] = highlights


if __name__ == '__main__':
    os.umask(0o077)
    source, destination = map(Path, sys.argv[1:3])
    if len(sys.argv) == 3:
        reproduce(source, destination)
    else:
        compare(source, destination, sys.argv[3])
        print(digest((destination/'agreement.json').read_bytes()))
        if len(sys.argv) == 5:
            print(*origins.build(source, Path(sys.argv[4]), destination, review=gallery))
