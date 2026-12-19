"""Four adjacent GWFP v4 exposures per existing control, for extra workload only."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import sys

from scripts import fire_position_views as batch
from scripts.fire_feature_maps import seal, store, checked, digest
from scripts.fire_fresh_source import require

STEPS = range(100, 104)


def prepare(root, out):
    import av
    from generic_agents.instance_live_video_runner import picture, _angle
    controls = batch.run.controls

    def extract(source):
        entry, path, frames, _ = source
        video = checked(path/'video.mp4', entry['video'])
        images = []
        with av.open(BytesIO(video), mode='r', format='mp4', options={'protocol_whitelist': 'pipe'}) as reader:
            stream, = reader.streams.video
            stream.thread_count = 2
            for frame, row in zip(reader.decode(stream), frames, strict=True):
                if row['i'] not in STEPS:
                    continue
                photo = picture(frame)
                key = row['watch']
                require(row['pts'] == frame.pts and _angle(frame) == 0 and digest(photo) == key,
                        'Wrong stress frame')
                base = frame.to_image()
                blobs = [store(out/key/'full.jpg', photo)]
                for i, rect in enumerate(controls.parts(base.size)):
                    _, blob = controls.render(base.crop(rect), controls.PROFILES['normal'])
                    blobs.append(store(out/key/f'{i}.jpg', blob))
                images.append(dict(id=key, frame=row['i'], pts=frame.pts, size=base.size, images=blobs))
        require([r['frame'] for r in images] == list(STEPS), 'Time-lapse window is incomplete')
        return dict(group=entry['video'], kind=entry['item']['kind'], rows=images)

    with ThreadPoolExecutor(3) as pool:
        groups = list(pool.map(extract, controls.fog.sources(root/'早期烟羽白化-1218')))
    require(len(groups) == 20 and len({r['id'] for g in groups for r in g['rows']}) == 80,
            'Unexpected stress panel')
    return seal(out/'windows.json', dict(groups=groups, baseline=controls.fog.BASELINE,
                                         code=digest(Path(__file__).read_bytes()), method=batch.run.method()))


def read(out, pin):
    record = json.loads(checked(out/'windows.json', pin))
    require(record['code'] == digest(Path(__file__).read_bytes())
            and record['baseline'] == batch.run.controls.fog.BASELINE
            and record['method'] == json.loads(json.dumps(batch.run.method())), 'Changed method')
    return record['groups']


def predict(root, out, pin):
    from generic_agents.fire_compute import load_detector
    groups = read(out, pin)
    net = load_detector('coreml')
    require((net.primary.digest, net.secondary.digest) == batch.run.trial.MODELS[:2], 'Wrong models')
    third = batch.run.bench.Candidate(root/'盲测/pyronear11.onnx')
    files = {}
    with ThreadPoolExecutor(3) as pool:
        for group in groups:
            for row in group['rows']:
                key = row['id']
                path = out/key/'results.json'
                if not path.exists():
                    views = []
                    for i, (bounds, sha) in enumerate(zip(batch.run.windows(row['size']), row['images'],
                                                         strict=True)):
                        file = 'full.jpg' if i == 0 else f'{i-1}.jpg'
                        photo = batch.run.bench._decode(checked(path.parent/file, sha))
                        tasks = [pool.submit(d, photo) for d in (net.primary, net.secondary, third)]
                        views.append([(p, batch.run.controls.project(bounds, row['size'], box))
                                      for p, box in (task.result() for task in tasks)])
                    seal(path, dict(key=key, views=views, inputs=pin))
                raw = path.read_bytes()
                result = json.loads(raw)
                require(result['key'] == key and result['inputs'] == pin, 'Foreign prediction')
                batch.run.choices(result['views'])
                files[key] = digest(raw)
            print('processed', len(files), flush=True)
    return seal(out/'scores.json', dict(files=files, inputs=pin))


if __name__ == '__main__':
    root = Path(sys.argv[1])
    out = root/batch.HOME/'stress'
    if len(sys.argv) == 2:
        print('inputs', prepare(root, out))
    else:
        print('scores', predict(root, out, sys.argv[2]))
