"""Replay the identical gateway candidates on publisher-confirmed smoke-free hard negatives."""
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
import os
from pathlib import Path
import sys

from PIL import Image

from scripts import fire_pyro25_predict as sweep
from scripts.fire_onset import require, read, fingerprint
from scripts.fire_pyro25_archive import seal

PIN = '1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'


def inputs(root):
    items = read(root/'外部干扰/manifest.json', PIN)
    require(len(items) == len({v['sha256'] for v in items}) == 681 and all(
            v['truth'] == 0 and v['label_basis'] == 'publisher_confirmed_no_smoke_v2_false_positive'
            for v in items), 'Unverified controls')
    return [(v['file'], v['sha256'], v['group']) for v in items]


def transcode(folder, name, digest):
    data = sweep.original(folder, name, digest)
    with Image.open(BytesIO(data)) as im:
        rgb = im.convert('RGB')
        rgb.thumbnail((1280, 720))
        stream = BytesIO()
        rgb.save(stream, format='JPEG', quality=72, optimize=False)
        return stream.getvalue()


def job(args):
    base, target, key, block = args
    receipt = target.with_suffix('.receipt')
    if target.exists():
        pin = read(receipt)
        result = read(target, pin)
        require(result['plan'] == key and [(v['file'], v['sha256'], v['group']) for v in
                result['rows']] == block, 'Checkpoint does not match')
        for row in result['rows']:
            data = transcode(base, row['file'], row['sha256'])
            require(fingerprint(data) == row['jpeg'], 'Changed gateway frame')
        return pin
    rows = []
    for name, sha, group in block:
        data = transcode(base, name, sha)
        rows.append(dict(file=name, sha256=sha, group=group, jpeg=fingerprint(data),
                         wire=sweep.score(sweep._decode(data))))
    pin = seal(target, dict(plan=key, rows=rows))
    seal(receipt, pin)
    return pin


def run(root, dest, workers, items):
    key = seal(dest/'control-plan.json', {**sweep.protocol(), 'images':PIN,
               'implementation':fingerprint(Path(__file__).read_bytes())})
    base = root/'外部干扰'
    jobs = [(base, dest/'results'/f'{i:04d}.json', key, items[i:i+8])
            for i in range(0, len(items), 8)]
    with ProcessPoolExecutor(workers, initializer=sweep.setup, initargs=(root,)) as pool:
        blocks = {}
        for j, pin in zip(jobs, pool.map(job, jobs), strict=True):
            blocks[j[1].name] = pin
            if len(blocks)%10 == 0:
                print(len(blocks), len(jobs), flush=True)
    print(seal(dest/'controls.json', dict(plan=key, blocks=blocks)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    root = Path(sys.argv[1]).resolve()
    run(root, root/'早期观测增补/干扰', int(sys.argv[2]), inputs(root))
