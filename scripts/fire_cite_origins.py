"""Retrospective sensitivity to the source of the smoke clock. Never export training labels."""
from collections import Counter
import os
from pathlib import Path
import re
from statistics import median
import sys
from urllib.parse import quote, unquote

from scripts import fire_cite_native as native, fire_cite_review as viewer
from scripts import fire_cite_score as score, fire_cite_spatial as spatial
from scripts.fire_cite_archive import check
from scripts.fire_external_fetch import archive
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_pair_data import LABELS
from scripts.fire_stream_gaps import iou

PAIR = '58d88c7f656fb8217d19fb141ddf3c4efe664bf94dd2f2f7d67ddd4fdc2586b8'
GEOMETRY = 'e5eec1f399a24c816c5ff9584e499ca6a533ba4242426586f89b0a3ed6613ac7'


def archive_time(frames):
    """A filename gives a signed displacement. Never borrow a time from another sequence."""
    origins = set()
    for frame in frames:
        name = unquote(frame['original'])
        match = re.fullmatch(r'(\d{10})(?:_([+-]\d{5}))?\.jpg', name)
        check(match and int(match[1]) == frame['epoch'], 'Camera filename does not match its epoch')
        origins.add(frame['epoch'] - int(match[2]) if match[2] else None)
    check(len(origins) == 1, 'Missing or inconsistent origin')
    return origins.pop()


def box_match(a, b):
    if not a or not b:
        return None
    x, y = (a[0]+a[2])/2, (a[1]+a[3])/2
    ratio = (b[2]-b[0])*(b[3]-b[1]) / ((a[2]-a[0])*(a[3]-a[1]))
    return dict(iou=iou(a, b), center=b[0] <= x <= b[2] and b[1] <= y <= b[3], area_ratio=ratio)


def pixel_box(values, width, height):
    if values is None:
        return None
    check(len(values) == 4 and all(type(v) is int for v in values) and
          0 <= values[0] < values[2] <= width and 0 <= values[1] < values[3] <= height,
          'Box does not fit this original')
    return [n / (height if i % 2 else width) for i, n in enumerate(values)]


def labels(directory):
    def names(part):
        name = 'anshumand-' + part + '.txt'
        raw = (directory/name).read_bytes()
        check(digest(raw) == LABELS[name], 'Changed corrections')
        return set(raw.decode().split())

    return (verified_json(directory/'all_boxes.json', LABELS['all_boxes.json']),
            names('mislabeled_fires'), names('omit_mislabeled'))


def roster(root):
    with archive(root) as z:
        names = [i.filename for i in z.infolist() if i.file_size and '/labels/hpwren_figlib_' in i.filename]
    check(len(names) == len(set(names)) == 10218, 'Duplicate or missing label records')
    return set(names)


def marked(frame, names):
    path = Path(frame['frame']).with_suffix('.txt')
    return 'pyronear2025/data/' + str(path.parent/'labels'/path.name) in names


def response(frames, at, arm):
    """Separate isolated signals, absent scores and earlier activations. Do not interpolate."""
    window = [f['flags'][arm] for f in frames if at <= f['t'] <= at+60]
    return dict(trigger=any(window), available=any(v is not None for v in window),
                prior=any(f['flags'][arm] for f in frames if f['t'] < at))


def timing(case, raw, names):
    frames = case['frames']
    times = {f['t'] for f in frames}
    start = archive_time(raw)
    records = [r['epoch'] for r in raw if r['epoch'] in times and marked(r, names)]
    left, right = case['left'], case['right']
    # These are catalog entries, not independently validated positive/negative judgments.
    observed = start in times
    review = dict(origin=start, sampled=observed, first_label=min(records, default=None),
                  before_left=any(t < left for t in records), left_label=left in records,
                  right_label=right in records, reference=right, last_clear=left)
    if observed:
        review['methods'] = {
            arm: dict(camera=response(frames, start, i), review=response(frames, right, i))
            for i, arm in enumerate(spatial.ARMS)
        }
    return review


def detail(frame, original, paired, refs):
    name = unquote(original['original'])[:-4]
    source = refs[0] + '/' + name
    boxes, excluded, omitted = refs[1]
    skip = refs[0] in excluded or source in omitted
    older = pixel_box(None if skip else boxes.get(source), paired['width'], paired['height'])
    data = dict(width=paired['width'], height=paired['height'], correction=skip, older=older,
                overlap=box_match(frame['ref'], older), detectors=[])
    for i, arm in enumerate(native.ARMS):
        obs = paired[arm]
        hit = obs['native_score'] >= .5
        check(frame['flags'][i] == (obs['mirror_score'] >= .5), 'Reference decision drift')
        reduced = obs['mirror_box'] if frame['flags'][i] else None
        check(frame['boxes'][i] == viewer.rectangle(reduced), 'Reference region changed')
        box = obs['native_box'] if hit else None
        data['detectors'].append(dict(native=hit, mirror=frame['flags'][i], box=box,
                                      native_match=iou(box, frame['ref']) if frame['ref'] else None,
                                      mirror_match=iou(reduced, frame['ref']) if frame['ref'] else None))
    return data


def compare_times(rows):
    out = {}
    for arm in spatial.ARMS:
        pairs = [r['methods'][arm] for r in rows]
        def totals(key):
            return dict(available=sum(p[key]['available'] for p in pairs),
                        hits=sum(p[key]['trigger'] for p in pairs),
                        clean=sum(p[key]['trigger'] and not p[key]['prior'] for p in pairs))
        out[arm] = dict(camera=totals('camera'), review=totals('review'),
                        both=sum(p['camera']['trigger'] and p['review']['trigger'] for p in pairs))
    return dict(count=len(rows), arms=out)


def summarize(rows):
    all_r = [r for r in rows if r['retained']]
    timed = [r for r in all_r if r['sampled'] and not r['prior_group']]
    filtered = [r for r in timed if not r['correction_or_repeat']]
    matched = [r for r in all_r if 'L' in r]
    conflicts = [r for r in matched if r['left_label']]
    clean = [r for r in matched if not r['L']['correction'] and not r['R']['correction']]
    report = dict(reviewed=len(rows), retained=len(all_r), sampled=sum(r['sampled'] for r in all_r),
                  missing_origin=sum(r['origin'] is None for r in rows), sensitivity=compare_times(timed),
                  without_corrections_or_repeats=compare_times(filtered),
                  matched=len(matched), paired_clock=compare_times([r for r in matched if r['sampled']]),
                  first_at_R=sum(r['first_label'] == r['reference'] for r in matched),
                  interrupted=sum(r['before_left'] and not r['left_label'] and r['right_label'] for r in matched),
                  left_label=len(conflicts), earlier=sum(r['before_left'] for r in conflicts),
                  exclusions=len(matched)-len(clean),
                  with_source_time=sum(r['origin'] is not None for r in conflicts),
                  origin_by_left=sum(r['origin'] is not None and r['origin'] <= r['last_clear'] for r in conflicts))
    for side in ('L', 'R'):
        data = [r[side] for r in matched]
        paired = [d['overlap'] for d in data if d['overlap']]
        spatial_summary = dict(both=len(paired), center=sum(v['center'] for v in paired),
                               aligned=sum(v['iou'] >= .5 for v in paired),
                               median_area_ratio=median([v['area_ratio'] for v in paired]) if paired else None)
        for i, arm in enumerate(native.ARMS):
            decisions = [d['detectors'][i] for d in data]
            spatial_summary[arm] = dict(
                transitions=dict(Counter(str(int(p['mirror']))+str(int(p['native'])) for p in decisions)),
                **{mode:sum(p[mode] is not None and p[mode] >= .5 for p in decisions)
                   for mode in ('native_match', 'mirror_match')})
        report[side] = spatial_summary
    return report


def build(root, metadata, output, *, review=None):
    native_dir = output/'公开原帧'
    check(not output.is_symlink() and not output.stat().st_mode & 0o077, 'Require private review directory')
    native_report = verified_json(native_dir/'pair.json', PAIR)
    check(native_report['native'] == native.NATIVE and native_report['archive'] == spatial.INDEX and
          not native_report['acceptance'] and not native_report['field_evidence'], 'Unrelated pairs')
    originals = native_report['records']
    check(score.infer.digest({f:digest((native_dir/f).read_bytes()) for f in originals}) == native.NATIVE,
          'Changed native endpoint')
    raw, _, _ = score.validate_sources(root)
    records = {r['name']:r for r in raw.values()}
    cases = viewer.rows(root, spatial.SUMMARY, geometry=viewer.spatial_evidence(root, GEOMETRY))
    trace = verified_json(root/'绝对时钟'/'lineage.json', score.LINEAGE)
    flagged = {v['name'] for v in trace['records'] if v['correction'] or v['omitted_frames']}
    replay = verified_json(root/'comparison.json', spatial.SUMMARY)
    flagged.update(v['name'] for v in replay['records'] if v['duplicates'])
    old = labels(metadata)
    names = roster(root)
    results = {}
    used = set()
    base = quote(os.path.relpath(root/'frames', output))
    for case in cases:
        case['mirrorDir'] = base + '/'
        if case['right'] is None:
            continue
        record = records[case['name']]
        frames = record['frames']
        row = timing(case, frames, names)
        row['retained'] = case['retained']
        row['correction_or_repeat'] = case['name'] in flagged
        row['prior_group'] = score.cross_gap([f['epoch'] for f in frames], record['human'])
        if case['matched']:
            for side, end in (('L','left'), ('R','right')):
                frame, = [f for f in case['frames'] if f['t'] == case[end]]
                source, = [f for f in frames if f['epoch'] == frame['t']]
                check(bool(frame['ref']) == marked(source, names), 'Archive label mismatch')
                file = frame['file']
                used.add(file)
                row[side] = detail(frame, source, originals[file], (case['name'], old))
                frame['full'] = row[side]
        case['origins'] = {k:row[k] for k in ('origin', 'sampled', 'first_label', 'before_left')}
        results[case['name']] = row
    check(used == originals.keys() and len(results) == 127, 'Study coverage changed')
    report = dict(native=PAIR, geometry=GEOMETRY, field_evidence=False, acceptance=False,
                  training=False, sources=LABELS, records=results, summary=summarize(list(results.values())))
    publish(output/'origins.json', report)
    if review:
        review(root, output, cases)
    path = output/('新增补查对照.html' if review else '首烟原图比对.html')
    html = viewer.render(cases)
    if path.exists():
        check(not path.is_symlink() and path.read_bytes() == html, 'Existing review differs')
    else:
        with path.open('xb') as file:
            file.write(html)
    return digest((output/'origins.json').read_bytes()), digest(html)


if __name__ == '__main__':
    os.umask(0o077)
    print(*build(*map(Path, sys.argv[1:])))
