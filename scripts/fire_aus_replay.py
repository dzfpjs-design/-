"""Compare whole and overlapping crops on a frozen Australian sample, before inspecting masks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

from PIL import Image

from scripts import fire_aus_source as aus, fire_bench as bench
from scripts.fire_feature_maps import seal, store, digest, checked
from scripts.fire_fresh_source import require
from scripts.fire_gateway_keyframes import OPTIONS, keyframe
from scripts.fire_sensor_size import PROFILES, render

SOURCE = '707af269532c286d1b5ec08814c1beb57c76927373f0493be8cfb2bc38037f7a'
THRESHOLD = 0.5
FULL = (0, 0, 3840, 2160)
# 60% width and height, anchored at each corner. No label-guided crop choice.
VIEWS = [FULL, *((x, y, x+2304, y+1296) for y in (0, 864) for x in (0, 1536))]
MODELS = (bench.PRIMARY, bench.SECONDARY, bench.CANDIDATE)


def project(bounds, box):
    if box is None:
        return None
    a, b, u, v = box
    require(0 <= a < u <= 1 and 0 <= b < v <= 1, 'Bad detector coordinates')
    x, y, r, s = bounds
    return [(x+a*(r-x))/FULL[2], (y+b*(s-y))/FULL[3],
            (x+u*(r-x))/FULL[2], (y+v*(s-y))/FULL[3]]


def ballot(outputs):
    # Pick the strongest joint detection before reading any ground truth.
    from generic_agents.smoke_sequence import _aligned
    choices = []
    for key, result in enumerate(outputs):
        (p, box), (q, other) = result[:2]
        if box and other and min(p, q) >= THRESHOLD and _aligned(box, other, .25):
            choices.append((p*q, -key, box if p >= q else other))
    return max(choices)[2] if choices else None


def method():
    return dict(source=SOURCE, codec=OPTIONS, windows=VIEWS, weights=MODELS, threshold=THRESHOLD,
                script=digest(Path(__file__).read_bytes()))


def prepare(root, out):
    from generic_agents.instance_live_video_runner import picture

    def convert(item):
        row, raw = item
        with Image.open(BytesIO(raw)) as image:
            require(image.size == FULL[2:] and image.format == 'JPEG', 'Expected a 4K JPEG')
            frame, packet = keyframe(image.convert('RGB'))
        photo = frame.to_image()
        hashes = []
        for i, crop in enumerate(VIEWS):
            size, blob = render(photo.crop(crop), PROFILES['normal'])
            require(size == (1280, 720) and len(blob) <= 1048576, 'Invalid model image')
            if not i:
                require(blob == picture(frame), 'Gateway image mismatch')
            hashes.append(store(out/row['sha256']/f'{i}.jpg', blob))
        return dict(sha=row['sha256'], images=hashes, packet=packet)

    protocol = seal(out/'method.json', method())
    with ThreadPoolExecutor(3) as pool:
        items = list(pool.map(convert, aus.images(root, SOURCE)))
    require(len(items) == len({v['sha'] for v in items}) == 70, 'Unexpected sample size')
    print('input', seal(out/'views.json', dict(protocol=protocol, items=items)))


def predict(root, out, pin):
    from generic_agents.fire_compute import load_detector
    items = json.loads(checked(out/'views.json', pin))
    require(items['protocol'] == seal(out/'method.json', method()), 'Changed protocol')
    pair = load_detector('coreml')
    require([pair.primary.digest, pair.secondary.digest] == list(MODELS[:2]), 'Wrong weights')
    third = bench.Candidate(root/'盲测/pyronear11.onnx')
    files = {}
    for ref in items['items']:
        key = ref['sha']
        path = out/key/'scores.json'
        if not path.exists():
            outputs, elapsed = [], []
            for i, (bounds, sha) in enumerate(zip(VIEWS, ref['images'], strict=True)):
                raw = checked(path.parent/f'{i}.jpg', sha)
                start = perf_counter()
                im = bench._decode(raw)
                result = []
                for detector in (pair.primary, pair.secondary, third):
                    confidence, box = detector(im)
                    require(0 <= confidence <= 1, 'Bad score')
                    result.append((confidence, project(bounds, box)))
                outputs.append(result)
                elapsed.append(round((perf_counter()-start)*1000, 3))
            seal(path, dict(protocol=items['protocol'], input=pin, sha=key, views=outputs,
                            full=ballot(outputs[:1]), corners=ballot(outputs[1:]), ms=elapsed))
        score = json.loads(path.read_bytes())
        require(score['protocol'] == items['protocol'] and score['input'] == pin
                and score['sha'] == key, 'Changed predictions')
        files[key] = digest(path.read_bytes())
        if len(files) % 10 == 0:
            print(len(files), flush=True)
    print('scores', seal(out/'scores.json', dict(input=pin, files=files)))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--predict', metavar='INPUT_SHA256')
    args = cli.parse_args()
    target = args.root/aus.HOME/'replay'
    if args.predict:
        predict(args.root, target, args.predict)
    else:
        prepare(args.root, target)
