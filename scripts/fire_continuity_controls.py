"""Replay two clocked GWFP interference clips or the other 18 ordinal-only controls."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


CLOCK = '2e37233275543cca157e48373c2a25bdc53a9f4d6b85edb83ebf24a75ac8ac91'
CLIPS = {8: 'fog05', 19: 'clear10'}
NATIVE = (3072, 2048)  # Decode checks every frame before cropping.
VIDEOS = 'b71eebf4e2d3fa3a1732e97cf629fd5ff9491e36defccbf1025508f306debce5'
REFERENCE = 'c283028f0abb22a2c061e0516af3a8ba3794be728b1aaa56e322d690d97c954e'
# Original complete runs are immutable. Never rebuild a missing receipt from a partial cache.
ORIGINAL = 'a462092cc99f68eba149d997d217799569cb26d59c3eda92e343e76bf7e101d1'


def require(test, error):
    if not test:
        raise ValueError(error)


def clocks(root):
    data = (root/'漏检与集中干扰-0113/clocks.json').read_bytes()
    require(sha256(data).hexdigest() == CLOCK, 'Changed camera timeline')
    return json.loads(data)


def verify_sources(videos):
    require(sha256(json.dumps(videos, sort_keys=True).encode()).hexdigest() == VIDEOS,
            'Different source clips')


def panel(root, extra):
    from scripts.fire_extra_fog import sources
    records = list(sources(root/'早期烟羽白化-1218'))
    videos, groups = {}, {}
    for n, (entry, _, frames, _) in enumerate(records):
        clip = ('clear' if n % 2 else 'fog') + f'{n//2+1:02d}'
        videos[clip] = entry['video']
        if extra and n not in CLIPS:
            groups[clip] = [dict(i=m['i'], jpeg=m['watch'], seconds=None) for m in frames]
    verify_sources(videos)
    if not extra:
        timed = clocks(root)
        require(all(timed['videos'][c] == videos[c] for c in CLIPS.values()), 'Wrong timeline')
        groups = timed['clips']
    return records, videos, groups


def decode(root, target):
    # PyAV and OpenCV can bundle different FFmpeg versions. Never import
    # the detector stack in the process that decodes the recording.
    import av
    from generic_agents.instance_live_video_runner import _angle, picture

    clip, path, windows, pts, videos, timeline = json.load(sys.stdin)
    verify_sources(videos)
    blob = Path(path).read_bytes()
    require(clip in videos and sha256(blob).hexdigest() == videos[clip],
            'Video is not the registered interference clip')
    if clip in CLIPS.values():
        require(timeline == clocks(root)['clips'][clip], 'Wrong camera clock')
    with av.open(BytesIO(blob), mode='r', format='mp4', options={'protocol_whitelist':'pipe'}) as stream:
        video, = stream.streams.video
        video.thread_count = 2
        for i, (frame, clock, stamp) in enumerate(zip(stream.decode(video), timeline,
                                                       pts, strict=True)):
            require(frame.pts == stamp and _angle(frame) == 0 and i == clock['i'], 'Wrong frame')
            jpeg = picture(frame)
            require(sha256(jpeg).hexdigest() == clock['jpeg'], 'Different gateway photo')
            (target/f'{i}-0.jpg').write_bytes(jpeg)
            image = frame.to_image()
            require(tuple(windows[0]) == (0, 0, *image.size), 'Resolution changed')
            for j, bounds in enumerate(windows[1:], 1):
                tile = image.crop(bounds)
                tile.thumbnail((1280, 720))
                tile.save(target/f'{i}-{j}.jpg', format='JPEG', quality=72, optimize=False)


def validate(record, expected, windows, spec):
    from scripts.fire_thai_replay import choices
    from generic_agents.smoke_sequence import _unit, _box

    require(record['spec'] == spec and record['input'] == expected and len(windows) == 5,
            'Detached replay results')
    choices(record['views'])
    require(all(_unit(s) and (b is None or _box(b)) for v in record['views'] for s, b in v),
            'Bad detector prediction')
    w, h = NATIVE
    for view, (x,y,r,bottom) in zip(record['views'], windows, strict=True):
        for _, box in view:
            if box:
                require(x/w <= box[0] < box[2] <= r/w and y/h <= box[1] < box[3] <= bottom/h,
                        'Projection outside source view')


def reference(root, path, video):
    from scripts.fire_feature_maps import checked
    folder = root/'独立首烟时序-1219/fog_v2/normal'
    ledger = json.loads(checked(folder/'index.json', REFERENCE))
    name = path.name+'.json'
    block = json.loads(checked(folder/name, ledger['files'][name]))
    require(block['method'] == ledger['method'] and block['video'] == video, 'Other detector reference')
    return block['rows']


def check_baseline(views, key, baseline, ref):
    require(key == baseline['watch'] == ref['watch']
            and (views[0][0][0] >= .5) is baseline['alarm'] is ref['alarm'], 'Alarm changed')
    for (s, box), head, position in zip(views[0][:2], ('primary','secondary'), ('box','other'), strict=True):
        old = ref[position]
        require(abs(s-baseline[head]) < 1.e-4 and abs(s-ref[head]) < 1.e-4
                and ((box is None and old is None) or (box and old and
                     max(abs(a-b) for a,b in zip(box,old,strict=True)) < 1.e-4)),
                'Full-view prediction drift')


def checkpoint(file, record=None):
    """Persist the receipt first. A missing result may be recomputed, never silently accepted."""
    from scripts.fire_feature_maps import digest, store, checked
    receipt = file.with_suffix('.sha256')
    if record is not None:
        raw = json.dumps(record, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        store(receipt, digest(raw).encode())
        store(file, raw)
    return checked(file, receipt.read_text())


def run(root, out, extra=False):
    from generic_agents.fire_compute import load_detector
    from scripts import fire_thai_replay as replay, fire_position_comparison as pc
    from scripts.fire_feature_maps import digest, seal

    records, videos, groups = panel(root, extra)
    probes = {m['id']: v for m,v,_ in pc.ordered(root, 'stress', pc.REFERENCE['stress'])}
    snapshots = pc.bg.read(root/pc.batch.HOME/'stress',
                           pc.read(root/pc.batch.HOME/'stress/scores.json', pc.REFERENCE['stress'])['inputs'])
    matches = {m['id']:m['images'] for g in snapshots for m in g['rows']}
    require(probes.keys() == matches.keys(), 'Wrong cached probes')
    controls = replay.controls
    pair = load_detector('coreml')
    require((pair.primary.digest, pair.secondary.digest) == replay.trial.MODELS[:2], 'Model drift')
    third = replay.bench.Candidate(root/'盲测/pyronear11.onnx')
    spec = seal(out/'spec.json', dict(clock=None if extra else CLOCK, models=replay.trial.MODELS,
                                      procedure=digest(Path(__file__).read_bytes()),
                                      baseline=controls.fog.BASELINE, method=replay.method()))
    files = {}
    with ThreadPoolExecutor(3) as pool:
        for clip, (entry, path, frames, scores) in zip(videos, records, strict=True):
            if clip not in groups:
                continue
            require(entry['video'] == videos[clip] and len(frames) == 180, 'Wrong source')
            # Archive frame.size refers to the gateway JPEG, not the recording.
            windows = replay.windows(NATIVE)
            loc = reference(root, path, entry['video'])
            with TemporaryDirectory(dir=out) as folder:
                payload = [clip, str(path/'video.mp4'), windows, [row['pts'] for row in frames],
                           videos, groups[clip]]
                subprocess.run([sys.executable, '-B', '-m', 'scripts.fire_continuity_controls',
                                'decode', str(root), folder], check=True,
                               input=json.dumps(payload).encode(), timeout=240)
                for row, stamp, base, ref in zip(frames, groups[clip], scores, loc, strict=True):
                    i, key = row['i'], row['watch']
                    require(i == stamp['i'] and key == stamp['jpeg'] and key not in files, 'Wrong exposure')
                    images = [(Path(folder)/f'{i}-{j}.jpg').read_bytes() for j in range(5)]
                    meta = dict(clip=clip, index=i, seconds=stamp['seconds'], images=list(map(digest, images)))
                    require(meta['images'][0] == key, 'Replaced photo')
                    file = out/clip/f'{i:03d}.json'
                    if key in probes and not file.exists():
                        require(meta['images'] == matches[key], 'Cached views do not match')
                        checkpoint(file, dict(input=meta, views=probes[key], spec=spec))
                    if not file.exists():
                        views = []
                        for window, jpeg in zip(windows, images, strict=True):
                            image = replay.bench._decode(jpeg)
                            tasks = [pool.submit(head, image) for head in (pair.primary, pair.secondary, third)]
                            views.append([(s, controls.project(window, NATIVE, b))
                                          for s, b in (t.result() for t in tasks)])
                        check_baseline(views, key, base, ref)
                        result = dict(input=meta, views=views, spec=spec)
                        validate(result, meta, windows, spec)
                        checkpoint(file, result)
                    raw = checkpoint(file)
                    result = json.loads(raw)
                    validate(result, meta, windows, spec)
                    check_baseline(result['views'], key, base, ref)
                    files[key] = digest(raw)
                    if len(files) % 10 == 0:
                        print('verified', len(files), flush=True)
    require(len(files) == (3240 if extra else 360), 'Incomplete controls')
    print(seal(out/'index.json', dict(spec=spec, files=files)), flush=True)


def ordered(root, folder, pin, *, extra=False):
    """Authenticate both the original, pinned 360-frame run and subsequent complete runs."""
    from scripts import fire_thai_replay as replay
    from scripts.fire_feature_maps import checked, digest
    records, videos, groups = panel(root, extra)
    index = json.loads(checked(folder/'index.json', pin))
    settings = json.loads(checked(folder/'spec.json', index['spec']))
    require(settings['clock'] == (None if extra else CLOCK) and settings['baseline'] == replay.controls.fog.BASELINE
            and settings['models'] == list(replay.trial.MODELS)
            and settings['method'] == json.loads(json.dumps(replay.method()))
            and (pin == ORIGINAL or settings['procedure'] == digest(Path(__file__).read_bytes())),
            'Wrong control protocol')
    files = dict(index['files'])
    require(len(files) == (3240 if extra else 360), 'Missing control results')
    windows = replay.windows(NATIVE)
    for clip, (entry, path, frames, scores) in zip(videos, records, strict=True):
        if clip not in groups:
            continue
        require(entry['video'] == videos[clip], 'Other video')
        locations = reference(root, path, entry['video'])
        for frame, stamp, base, ref in zip(frames, groups[clip], scores, locations, strict=True):
            key, i = frame['watch'], frame['i']
            require(stamp['i'] == i == ref['i'] and stamp['jpeg'] == key
                    and ref['pts'] == frame['pts'] and key in files, 'Timeline mismatch')
            file = folder/clip/f'{i:03d}.json'
            raw = checked(file, files.pop(key))
            if pin != ORIGINAL:
                require(raw == checkpoint(file), 'Row changed')
            record = json.loads(raw)
            images = record['input']['images']
            require(len(images) == 5 and images[0] == key, 'Different camera photo')
            expected = dict(clip=clip, index=i, seconds=stamp['seconds'], images=images)
            validate(record, expected, windows, index['spec'])
            check_baseline(record['views'], key, base, ref)
            meta = dict(id=key, camera=clip, group=clip, frame=i)
            if extra:
                meta['window'] = 1  # Relative sequence only. No inferred elapsed seconds.
            else:
                meta['stamp'] = stamp['seconds']
            yield meta, record['views'], checked(path/f'{i}.jpg', key)
    require(not files, 'Unused control results')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['decode', 'replay', 'additional'])
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.action == 'decode':
        decode(args.root, args.output)
    else:
        run(args.root, args.output, args.action == 'additional')
