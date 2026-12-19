"""Replay time-ordered originals through the gateway. No labels, devices or business writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from itertools import islice
import json
from pathlib import Path
from time import perf_counter

from PIL import Image

from scripts import fire_thai_replay as run
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_fresh_source import require
from scripts.fire_track_detect import INPUTS

HOME = '远近烟羽同屏-1219'


def originals(root, part, pin):
    if part == 'vn':
        from scripts import fire_vn_source as vn
        yield from vn.images(root, pin)
        return
    require(part == 'archive' and pin == INPUTS, 'Unknown source')
    source = json.loads(checked(root/'跟踪核验/inputs.json', pin))
    require(len(source) == len({item['digest'] for item in source}) == 462, 'Archive changed')
    for item in source:
        path = (root/item['file']).resolve()
        require(path.is_relative_to(root.resolve()), 'Outside archive')
        w, h = item['size']
        yield dict(id=item['digest'], group=item['group'], camera=item['site'], stamp=item['stamp'],
                   width=w, height=h, sha256=item['digest']), checked(path, item['digest'])


def prepare(root, part, pin):
    from generic_agents.instance_live_video_runner import picture
    out = root/HOME/part
    protocol = seal(out/'protocol.json', dict(part=part, source=pin, codec=run.method(),
                                             code=digest(Path(__file__).read_bytes())))

    def encode(item):
        row, raw = item
        size = row['width'], row['height']
        require(digest(raw) == row['sha256'], 'Wrong image')
        with Image.open(BytesIO(raw)) as src:
            require(src.size == size and src.getexif().get(274, 1) == 1, 'Unexpected geometry')
            frame, packet = run.keyframe(run.even(src.convert('RGB')))
        photo = frame.to_image().crop((0, 0, *size))
        images = []
        for i, bounds in enumerate(run.windows(size)):
            dims, jpg = run.render(photo.crop(bounds), run.PROFILES['normal'])
            require(0 < dims[0] <= 1280 and 0 < dims[1] <= 720 and len(jpg) <= 1048576, 'Bad frame')
            if i == 0 and size == (frame.width, frame.height):
                require(jpg == picture(frame), 'Different gateway frame')
            images.append(store(out/row['sha256']/f'{i}.jpg', jpg))
        return dict(row=row, packet=packet, images=images)

    items = []
    with ThreadPoolExecutor(3) as pool:
        stream = iter(originals(root, part, pin))
        while batch := list(islice(stream, 24)):
            items.extend(pool.map(encode, batch))
            print('prepared', len(items), flush=True)
    require(items and len({r['row']['sha256'] for r in items}) == len(items), 'Repeated input')
    return seal(out/'views.json', dict(protocol=protocol, items=items))


def inputs(root, part, index):
    out = root/HOME/part
    record = json.loads(checked(out/'views.json', index))
    meta = json.loads(checked(out/'protocol.json', record['protocol']))
    require(meta['part'] == part and meta['code'] == digest(Path(__file__).read_bytes())
            and meta['codec'] == json.loads(json.dumps(run.method())), 'Changed protocol')
    rows = [r for r, _ in originals(root, part, meta['source'])]
    require(rows == [v['row'] for v in record['items']], 'Different inputs')
    return record['items']


def predict(root, part, index):
    from generic_agents.fire_compute import load_detector
    out = root/HOME/part
    refs = inputs(root, part, index)
    pair = load_detector('coreml')
    require((pair.primary.digest, pair.secondary.digest) == run.trial.MODELS[:2], 'Wrong weights')
    nets = pair.primary, pair.secondary, run.bench.Candidate(root/'盲测/pyronear11.onnx')
    saved = {}
    with ThreadPoolExecutor(3) as pool:
        for ref in refs:
            row = ref['row']
            key, size = row['sha256'], (row['width'], row['height'])
            path = out/key/'scores.json'
            if not path.exists():
                views, times = [], []
                for i, (bounds, sha) in enumerate(zip(run.windows(size), ref['images'], strict=True)):
                    jpg = checked(path.parent/f'{i}.jpg', sha)
                    start = perf_counter()
                    photo = run.bench._decode(jpg)
                    results = [pool.submit(net, photo) for net in nets]
                    views.append([(p, run.controls.project(bounds, size, box))
                                  for p, box in (task.result() for task in results)])
                    times.append(round((perf_counter()-start)*1000, 3))
                seal(path, dict(input=index, sha=key, views=views, ms=times, choices=run.choices(views)))
            raw = path.read_bytes()
            run.validate_output(json.loads(raw), index, key)
            saved[key] = digest(raw)
            if len(saved) % 12 == 0:
                print('processed', len(saved), flush=True)
    require(len(saved) == len(refs), 'Duplicate photograph')
    return seal(out/'scores.json', dict(input=index, files=saved))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('part', choices=('archive', 'vn'))
    parser.add_argument('--source', default=INPUTS)
    parser.add_argument('--predict')
    args = parser.parse_args()
    if args.predict:
        print('scores', predict(args.root, args.part, args.predict))
    else:
        print('input', prepare(args.root, args.part, args.source))
