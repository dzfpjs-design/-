"""Lock same-image predictions without access to test label files or a live workspace."""
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import cv2
from PIL import Image

from scripts import fire_pyro25_archive as source, fire_bench, fire_sensitive
from scripts.fire_onset import fingerprint, read, require
from generic_agents.smoke_detector import _decode

IMAGES = 'dd6820eed13fa95ad948907dab2cdda763dde9bb3f40a0605f822e18b9982d2e'
MODELS = ('primary', 'secondary', 'sensitive', 'raccoon', 'windows', 'supported')
THRESHOLD = .5


def protocol():
    from scripts import fire_canopy
    return dict(images=IMAGES, threshold=THRESHOLD, models=MODELS, cv=cv2.__version__,
                source=[fingerprint(Path(v).read_bytes()) for v in
                        (__file__, fire_canopy.__file__, fire_sensitive.__file__, source.__file__)],
                weights=[fire_bench.PRIMARY, fire_bench.SECONDARY, fire_sensitive.MODEL,
                         fire_canopy.MODELS['raccoon'][2]], provider=os.environ['GA_SMOKE_PROVIDER'])


def setup(root):
    from generic_agents.fire_compute import load_detector
    from scripts import fire_canopy
    global pair, sensitive, raccoon
    cv2.setNumThreads(1)
    pair = load_detector(os.environ['GA_SMOKE_PROVIDER'])
    require([pair.primary.digest, pair.secondary.digest] == protocol()['weights'][:2], 'Wrong detector')
    sensitive = fire_sensitive.Sensitive(root/fire_sensitive.HOME/'sensitive-cpu.tar.gz')
    raccoon = fire_canopy.load(root/fire_canopy.HOME/'权重', 'raccoon')


def windows(w, h):
    side = min(w, h)
    require(w >= h and w <= 2*side, 'Invalid camera aspect')
    return sorted({0, (w-side)//2, w-side})


def position(box, x, w, h):
    l, t, r, b = box
    if (x and l <= .01) or (x+h < w and r >= .99):
        return None
    return [(x+l*h)/w, t, (x+r*h)/w, b]


def first(items):
    return max(items, key=lambda v:v[0], default=(0., None))


def crops(img):
    from scripts.fire_canopy import detect
    h, w = img.shape[:2]
    proposals = []
    for x in windows(w, h):
        for prob, raw in detect(raccoon, img[:, x:x+h]):
            region = position(raw, x, w, h)
            if region:
                proposals.append((prob, region))
    return first(proposals)


def agree(primary, extra, context):
    from scripts.fire_onset_rank import iou
    if primary[0] >= THRESHOLD:
        return primary
    if extra[0] >= THRESHOLD and extra[1] and any(
            score >= .2 and region and iou(region, extra[1]) >= .3 for score, region in context):
        return extra
    return primary


def score(image):
    from scripts.fire_canopy import detect
    methods = [pair.primary, pair.secondary, sensitive, lambda im:first(detect(raccoon, im)), crops]
    values = {}
    elapsed = {}
    for method, call in zip(MODELS[:-1], methods, strict=True):
        start = perf_counter()
        values[method] = call(image)
        elapsed[method] = round(1000*(perf_counter()-start), 3)
    values['supported'] = agree(values['primary'], values['windows'],
                                [values[n] for n in ('secondary', 'sensitive', 'raccoon')])
    return dict(scores=values, elapsed=elapsed)


def batch(args):
    folder, path, key, block = args
    if path.exists():
        item = json.loads(path.read_bytes())
        pin = read(path.with_suffix('.receipt'))
        require(pin == fingerprint(path.read_bytes()) and item['plan'] == key and
                [(r['file'], r['digest']) for r in item['rows']] == block, 'Different inference inputs')
        for name, digest in block:
            original(folder, name, digest)
        return pin
    results = []
    for name, digest in block:
        raw = original(folder, name, digest)
        image = _decode(raw)
        h, w = image.shape[:2]
        with Image.open(BytesIO(raw)) as im:
            reduced = im.convert('RGB')
            reduced.thumbnail((1280,720))
            stream = BytesIO()
            reduced.save(stream, format='JPEG', quality=72, optimize=False)
        wire = stream.getvalue()
        results.append(dict(file=name, digest=digest, size=[w,h], pixels=fingerprint(image.tobytes()),
                            source=score(image), wire=score(_decode(wire)), jpeg=fingerprint(wire)))
    pin = source.seal(path, dict(plan=key, rows=results))
    source.seal(path.with_suffix('.receipt'), pin)
    return pin


def original(folder, name, key):
    path = (folder/name).resolve()
    require(path.is_relative_to(folder), 'Outside archive')
    data = path.read_bytes()
    require(fingerprint(data) == key, 'Changed source')
    return data


def run(root, folder, workers):
    images = read(folder/'images.json', IMAGES)['files']
    launch = source.seal(folder/'protocol.json', protocol())
    items = sorted(images.items())
    require(len(items) == 536 and all(name.endswith('.jpg') for name, _ in items), 'Changed set')
    jobs = [(folder, folder/'passes'/f'{i:04d}.json', launch, items[i:i+8])
            for i in range(0, len(items), 8)]
    blocks = {}
    with ProcessPoolExecutor(workers, initializer=setup, initargs=(root,)) as pool:
        for i, (job, pin) in enumerate(zip(jobs, pool.map(batch, jobs), strict=True)):
            blocks[job[1].name] = pin
            if i%5 == 0:
                print(i+1, len(jobs), flush=True)
    print(source.seal(folder/'predictions.json', dict(plan=launch, blocks=blocks)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]))
