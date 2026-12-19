"""Freeze FireSpot-CNX decisions without opening any masks. No alarm or model writes."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

from PIL import Image

from scripts import fire_thai_source as th, fire_aus_audit as audit, fire_aus_replay as trial
from scripts import fire_aus_controls as controls, fire_aus_overlap as spatial, fire_bench as bench
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_fresh_source import require
from scripts.fire_gateway_keyframes import keyframe, OPTIONS
from scripts.fire_sensor_size import render, PROFILES

SOURCE = '55025cc962202118ee27f00eb9a8d83598f27d0eb899c833a13673e63cc64ece'
RULE = '53d98a2d8c564ad4a80c77e31f61c70e1b1ec66eda61f64768c28f2bd3da257e'
HOME = th.HOME + '/comparison'


def method():
    code = {name: digest(Path(__file__).with_name('fire_'+name+'.py').read_bytes())
            for name in ('thai_source', 'thai_replay', 'aus_replay', 'aus_audit', 'aus_controls',
                         'aus_overlap', 'extra_rule', 'bench', 'gateway_keyframes', 'sensor_size')}
    require(code['aus_overlap'] == RULE, 'Original spatial rule required')
    return dict(code=code, index=SOURCE, primary='same', unit='view', outcome='mask_center',
                reference=trial.THRESHOLD, models=trial.MODELS, codec=OPTIONS, pad='edge')


def validate(rows):
    groups = defaultdict(set)
    for row in rows:
        group = row['group']
        require(group != th.EXPOSED and group[:2] == row['area'], 'Ineligible scene')
        groups[group].add(row['view'])
    require(len(rows) == len({v['sha256'] for v in rows}) == len({v['id'] for v in rows}) == 56
            and len(groups) == 28 and all(len(v) == 2 for v in groups.values()),
            'Expect two distinct views in each of 28 scenes')


def even(image):
    w, h = image.size
    if not (w % 2 or h % 2):
        return image
    canvas = Image.new('RGB', (w+w%2, h+h%2))
    canvas.paste(image)
    if w % 2:
        canvas.paste(image.crop((w-1, 0, w, h)), (w, 0))
    if h % 2:
        canvas.paste(canvas.crop((0, h-1, canvas.width, h)), (0, h))
    return canvas


def windows(size):
    return [(0, 0, *size), *controls.parts(size)]


def prepare(root, out):
    from generic_agents.instance_live_video_runner import picture

    def convert(item):
        row, jpg = item
        size = row['width'], row['height']
        with Image.open(BytesIO(jpg)) as src:
            require(src.size == size and src.format == 'JPEG' and src.getexif().get(274, 1) == 1,
                    'Unexpected JPEG geometry')
            frame, packet = keyframe(even(src.convert('RGB')))
        photo = frame.to_image().crop((0, 0, *size))
        views = []
        for i, rect in enumerate(windows(size)):
            dims, blob = render(photo.crop(rect), PROFILES['normal'])
            require(dims[0] <= 1280 and dims[1] <= 720 and len(blob) <= 1048576, 'Bad input')
            if i == 0 and size == (frame.width, frame.height):
                require(blob == picture(frame), 'Different gateway rendering')
            views.append(store(out/row['sha256']/f'{i}.jpg', blob))
        return dict(row=row, images=views, packet=packet)

    protocol = seal(out/'method.json', method())
    with ThreadPoolExecutor(2) as pool:
        items = list(pool.map(convert, th.images(root, SOURCE)))
    validate([v['row'] for v in items])
    return seal(out/'views.json', dict(protocol=protocol, items=items))


def inputs(root, out, pin):
    data = json.loads(checked(out/'views.json', pin))
    require(data['protocol'] == seal(out/'method.json', method()), 'Changed protocol')
    rows = [row for row, _ in th.images(root, SOURCE)]
    validate(rows)
    require([v['row'] for v in data['items']] == rows, 'Changed cohort')
    return data['items']


def choices(views):
    require(len(views) == 5 and all(len(v) == 3 for v in views)
            and all(0 <= p <= 1 for v in views for p, _ in v), 'Missing detector result')
    selections = audit.selections(dict(views=views, full=trial.ballot(views[:1]),
                                       corners=trial.ballot(views[1:])))
    return {**selections, **spatial.hints(views[1:])}


def validate_output(result, pin, key):
    require(result['input'] == pin and result['sha'] == key and len(result['ms']) == 5
            and result['choices'] == choices(result['views']), 'Changed predictions')


def predict(root, out, pin):
    from generic_agents.fire_compute import load_detector
    items = inputs(root, out, pin)
    pair = load_detector('coreml')
    require((pair.primary.digest, pair.secondary.digest) == trial.MODELS[:2], 'Wrong weights')
    third = bench.Candidate(root/'盲测/pyronear11.onnx')
    files = {}
    for ref in items:
        row = ref['row']
        size = row['width'], row['height']
        key = row['sha256']
        path = out/key/'scores.json'
        if not path.exists():
            views, elapsed = [], []
            for i, (bounds, sha) in enumerate(zip(windows(size), ref['images'], strict=True)):
                raw = checked(path.parent/f'{i}.jpg', sha)
                start = perf_counter()
                im = bench._decode(raw)
                result = []
                for detector in (pair.primary, pair.secondary, third):
                    p, box = detector(im)
                    result.append((p, controls.project(bounds, size, box)))
                views.append(result)
                elapsed.append(round((perf_counter()-start)*1000, 3))
            seal(path, dict(input=pin, sha=key, views=views, choices=choices(views), ms=elapsed))
        raw = path.read_bytes()
        validate_output(json.loads(raw), pin, key)
        files[key] = digest(raw)
        if len(files) % 8 == 0:
            print(len(files), flush=True)
    return seal(out/'scores.json', dict(input=pin, files=files))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--predict', metavar='INPUT_SHA256')
    args = cli.parse_args()
    folder = args.root/HOME
    if args.predict:
        print('scores', predict(args.root, folder, args.predict))
    else:
        print('input', prepare(args.root, folder))
