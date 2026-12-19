"""Offline GWFP v4 same-frame, two-scale review workload. Never a camera-day rate."""
import argparse
from collections import Counter, deque
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

from scripts import fire_bench as bench, fire_extra_rule as rule, fire_patch_clips as clips
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_fresh_source import require
from scripts.fire_sensor_size import PROFILES, render

BASELINE = 'db9a3c6bd8393c1dc5f3dd8c8c569f383a01abeab195359902045835fa6a1f73'
RULE = '4eee384e9339585b323ebb506ef355c9711089286cf7bde9f3ebded5f8dd22fd'
MODELS = [bench.PRIMARY, bench.SECONDARY]
FLAGS = ('alarm', 'weak', 'follow', 'existing', 'pair', 'cross', 'screened', 'combined')


def read(path, pin):
    return json.loads(checked(path, pin))


def method():
    checked(Path(rule.__file__), RULE)
    return dict(rule=RULE, baseline=BASELINE, models=MODELS, threshold=.5, step=60, window=300,
                source=digest(Path(__file__).read_bytes()), bounds=list(PROFILES['primary']))


def sources(folder):
    index = read(folder/'fog'/'baseline.json', BASELINE)
    require(len(index['files']) == 20, 'Expected 20 clips')
    for job, pin in zip(clips.frames(folder, index['decoded']), index['files'], strict=True):
        entry, checksum, path, frames = job
        score = read(path/'baseline.json', pin)
        require(score['decoded'] == checksum and score['models'] == MODELS, 'Wrong baseline')
        require(len(frames) == len(score['scores']) == 180, 'Incomplete clip')
        yield entry, path, frames, score['scores']


def detector():
    from generic_agents.fire_compute import load_detector
    net = load_detector('coreml')
    require([net.primary.digest, net.secondary.digest] == MODELS, 'Wrong weights')
    return net


def candidate(row):
    return bool(row['good'] and not (row['alarm'] or row['weak'] or row['follow'] or row['cue'])
                and rule.agrees(row['box'], row['other']))


def verify(frame, ref, row):
    require(frame['watch'] == ref['watch'] == row['watch'] and row['stream'] == frame['group']
            and all(frame[k] == row[k] for k in ('i', 'pts', 'stamp')), 'Exposure mismatch')
    require(all(row[k] is ref[k] for k in ('good', 'weak', 'alarm', 'follow')), 'Baseline decision changed')
    require(all(abs(row[k]-ref[k]) < .0001 for k in ('primary', 'secondary')), 'Baseline score changed')
    a, b = row['cue'], ref['cue']
    require((a is None and b is None) or (a and b and len(a) == len(b) == 4
            and all(abs(x-y) < .0001 for x, y in zip(a, b))), 'Baseline review region changed')
    require(row['pair'] is candidate(row), 'Incorrect export selection')


def detect(net, path, frames):
    from generic_agents.fire_visibility import inspect_frames
    from generic_agents.fire_watch_focus import location, review_cue
    net._history.clear()
    for frame in frames:
        stream = frame['group']
        raw = checked(path/(str(frame['i'])+'.jpg'), frame['watch'])
        when = datetime.fromtimestamp(frame['stamp'], timezone.utc)
        start = perf_counter()
        output = net.analyze(raw, captured_at=when, scope_id='archive', source_id=stream,
                             view_id=stream, threshold=.5)
        res, = inspect_frames([output], [(when, raw)])
        require(res['secondary_score'] is not None, 'Missing secondary detector')
        good = (res['visibility'] == 'detail' and not res.get('signal_missing') and not res.get('view_changed')
                and res.get('observation_issue') not in ('frozen', 'low_detail', 'stale'))
        weak = res['category'] == 'weak'
        cue = location(res, .5)
        if not cue and good and weak:
            cue = review_cue(dict(res, threshold=.5))
        row = dict(i=frame['i'], stamp=frame['stamp'], pts=frame['pts'], stream=stream, watch=frame['watch'],
                   alarm=res['alarm'], follow=res['follow_up'], weak=weak, good=good, cue=cue,
                   box=res['box'], other=res['secondary_box'], primary=res['smoke_probability'],
                   secondary=res['secondary_score'], normal_ms=round(1000*(perf_counter()-start), 3))
        yield dict(row, pair=candidate(row))


def current_reference(path, frames, scores):
    """The earlier ledger predates the lower-only visibility rule (34c369f).

    Reconstruct the changed visibility from the pinned JPEG, independent of
    predictions. No alarm, weak flag, follow up, box score or clock may drift.
    """
    from generic_agents.fire_visibility import _quality
    for item, ref in zip(frames, scores, strict=True):
        image = checked(path/(str(item['i'])+'.jpg'), item['watch'])
        _, _, lower_only = _quality(image)
        if lower_only:
            yield dict(ref, good=False, cue=None)
        else:
            yield ref


def batches(folder, out, net=None):
    spec = method()
    base = out/'normal'
    if net is not None:
        protocol = seal(base/'method.json', spec)
    else:
        indexed = json.loads((base/'index.json').read_bytes())
        protocol = indexed['method']
        require(read(base/'method.json', protocol) == spec, 'Different protocol')
    pins = {}
    for entry, path, frames, old in sources(folder):
        old = list(current_reference(path, frames, old))
        file = base/(path.name+'.json')
        if net is not None and not file.exists():
            rows = list(detect(net, path, frames))
            for f, ref, row in zip(frames, old, rows, strict=True):
                verify(f, ref, row)
            seal(file, dict(method=protocol, video=entry['video'], rows=rows))
        pin = digest(file.read_bytes()) if net is not None else indexed['files'][file.name]
        block = read(file, pin)
        require(block['method'] == protocol and block['video'] == entry['video'], 'Wrong clip')
        for f, ref, row in zip(frames, old, block['rows'], strict=True):
            verify(f, ref, row)
        pins[file.name] = pin
        yield entry, path, frames, block['rows']
    if net is None:
        require(pins == indexed['files'], 'Unexpected clips')
    else:
        print('normal', seal(base/'index.json', dict(method=protocol, files=pins)), flush=True)


def normal(folder, out):
    total = 0
    for i, (_, path, _, rows) in enumerate(batches(folder, out, detector())):
        total += sum(row['pair'] for row in rows)
        print(i+1, path.name, 'cumulative pairs', total, flush=True)


def enlarge(entry, path, frames, selected, dest):
    if not selected:
        return {}
    import av
    from generic_agents.instance_live_video_runner import _angle, picture
    blob = checked(path/'video.mp4', entry['video'])
    result = {}
    with av.open(BytesIO(blob), mode='r', format='mp4', options={'protocol_whitelist': 'pipe'}) as video:
        stream, = video.streams.video
        require(stream.frames == len(frames), 'Different video length')
        stream.thread_count = 2
        for frame, src in zip(video.decode(stream), frames, strict=True):
            require(frame.pts == src['pts'], 'Video PTS mismatch')
            if src['i'] not in selected:
                continue
            require(_angle(frame) == 0 and digest(picture(frame)) == src['watch'], 'Different decoded frame')
            size, data = render(frame.to_image(), PROFILES['primary'])
            require(list(size) != src['size'] and 0 < len(data) <= 1048576, 'Not a second scale')
            key = str(src['i'])
            result[key] = dict(pts=frame.pts, watch=src['watch'], size=size, sha=store(dest/(key+'.jpg'), data))
    require(set(result) == set(map(str, selected)), 'Missing candidates')
    return result


def export(folder, out):
    files = {}
    for entry, path, frames, rows in batches(folder, out):
        ids = {r['i'] for r in rows if r['pair']}
        files[path.name] = enlarge(entry, path, frames, ids, out/'large'/path.name)
        print('decoded', len(files), 'large', len(ids), flush=True)
    print('export', seal(out/'large'/'index.json', dict(
        normal=digest((out/'normal'/'index.json').read_bytes()), files=files)))


def score(rows, dest, images, net):
    require(set(images) == {str(r['i']) for r in rows if r['pair']}, 'Wrong candidates')
    history = deque(maxlen=32)
    for row in rows:
        key = str(row['i'])
        if row['pair']:
            meta = images[key]
            require(row['pts'] == meta['pts'] and row['watch'] == meta['watch'], 'Different image')
            raw = checked(dest/(key+'.jpg'), meta['sha'])
            image = bench._decode(raw)
            big, aux = net.primary(image), net.secondary(image)
            row = dict(row, big=big[1], aux=aux[1], enlarged_scores=[big[0], aux[0]])
        flags = rule.propose(row, history)
        require(flags['pair'] == row['pair'], 'Inconsistent pair test')
        history.append(row)
        existing = bool(row['alarm'] or row['weak'] or row['follow'] or row['cue'])
        yield dict(row, **flags, existing=existing, combined=existing or flags['screened'])


def count(rows):
    summary = Counter(frames=len(rows), clips=1)
    for flag in FLAGS:
        stamps = [r['stamp'] for r in rows if r[flag]]
        summary[flag] = len(stamps)
        summary[flag+'_clips'] = int(bool(stamps))
        summary[flag+'_windows'] = int(bool(stamps)) + sum(b-a > 300 for a, b in zip(stamps, stamps[1:]))
    return summary


def report(folder, out):
    dest = out/'large'
    raw = (dest/'index.json').read_bytes()
    archive = json.loads(raw)
    checked(out/'normal'/'index.json', archive['normal'])
    net = detector() if any(archive['files'].values()) else None
    totals = {k: Counter() for k in ('fog', 'control', 'all')}
    pins = {}
    for entry, path, _, rows in batches(folder, out):
        images = archive['files'][path.name]
        scored = list(score(rows, dest/path.name, images, net))
        kind = entry['item']['kind']
        partial = count(scored)
        totals[kind].update(partial)
        totals['all'].update(partial)
        pins[path.name] = seal(out/'scores'/(path.name+'.json'),
                               dict(kind=kind, video=entry['video'], rows=scored, count=partial))
    require(pins.keys() == archive['files'].keys(), 'Unexpected video set')
    for k, values in totals.items():
        print(k, {name: values[name] for name in ('frames', 'alarm', 'existing', 'pair', 'cross',
              'screened', 'screened_windows', 'existing_windows', 'combined_windows')})
    print('result', seal(out/'result.json', dict(export=digest(raw), files=pins, totals=totals)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('step', choices=('normal', 'export', 'report'))
    parser.add_argument('folder', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    {'normal': normal, 'export': export, 'report': report}[args.step](args.folder, args.out)
