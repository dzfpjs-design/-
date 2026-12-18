"""Offline detector diagnostic. Keep the native peak and the next 511 ranked boxes."""
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
from pathlib import Path
import argparse
import json
import os

import cv2
import numpy as np
import onnxruntime

from generic_agents import smoke_detector
from scripts import fire_feature_maps as files, fire_lens_detect as lens
from scripts.fire_onset import require

TOP = 512
BLOCK = 32
KINDS = ('primary', 'secondary')


def inputs(folder, pin):
    rows = json.loads(files.checked(folder/'inputs.json', pin))['rows']
    require(len(rows) == len({r['key'] for r in rows}) == 2919, 'Different sample')
    require([sum(r['edition'] == k for r in rows) for k in ('1.0', '2.0')] == [730, 2189],
            'Wrong archive split')
    return rows


def proposal(image, detector):
    batch, geometry = lens.pack(image, detector.size, True)
    values = detector.model.run(None, {detector.name: batch})[0]
    boxes = lens.decode(values, geometry)
    idx = np.argsort(-boxes[:, 4], kind='stable')[:TOP]
    require(len(idx) == TOP, 'Invalid head output')
    # A peak clipped entirely into the letterbox is not a detection. Do not
    # treat the next valid proposal as if it had been emitted by the gateway.
    best = int(values[0, 4].argmax())
    peak = lens.decode(values[:, :, best:best+1], geometry)
    return boxes[idx], (peak[0] if len(peak) else np.zeros(5, np.float32))


def detect(args):
    root, row = args
    source = (root/row['file']).resolve()
    require(source.is_relative_to(root), 'Image outside archive')
    image = smoke_detector._decode(files.checked(source, row['key']))
    require(list(image.shape[1::-1]) == row['size'], 'Incorrect crop geometry')
    native, peaks = zip(*(proposal(image, getattr(lens.pair, name)) for name in KINDS), strict=True)
    return np.stack(native), np.stack(peaks)


def settings(pin):
    return dict(source=pin, top=TOP, block=BLOCK, weights=[lens.PRIMARY, lens.SECONDARY],
                opencv=cv2.__version__, onnxruntime=onnxruntime.__version__,
                code=[files.digest(Path(f).read_bytes())
                      for f in (__file__, lens.__file__, smoke_detector.__file__)])


def decode(root, batch, tip):
    require(tip['keys'] == [t['key'] for t in batch], 'Batch order changed')
    buf = files.checked(root/tip['path'], tip['digest'])
    with np.load(BytesIO(buf), allow_pickle=False) as pack:
        proposals, peaks = pack['boxes'], pack['peaks']
    require(proposals.shape == (len(batch), 2, TOP, 5) and peaks.shape == (len(batch), 2, 5),
            'Changed candidate geometry')
    require(np.isfinite(proposals).all() and np.isfinite(peaks).all() and
            np.all(np.diff(proposals[..., 4], axis=-1) <= 0), 'Invalid scores')
    return zip(batch, proposals, peaks, strict=True)


def run(root, pin, workers):
    rows = inputs(root, pin)
    output = root/'predictions'
    plan = files.seal(output/'plan.json', settings(pin))
    parts = []
    with ProcessPoolExecutor(max_workers=workers, initializer=lens.init) as pool:
        for offset in range(0, len(rows), BLOCK):
            index = output/f'{offset}.json'
            data = f'{offset}.npz'
            batch = rows[offset:offset+BLOCK]
            if index.exists():
                record = json.loads(index.read_bytes())
                require(record['plan'] == plan and record['path'] == data, 'Wrong checkpoint')
            else:
                candidates, peaks = zip(*pool.map(detect, [(root, row) for row in batch]), strict=True)
                buffer = BytesIO()
                np.savez_compressed(buffer, boxes=np.stack(candidates), peaks=np.stack(peaks))
                sha = files.store(output/data, buffer.getvalue())
                record = dict(path=data, plan=plan, keys=[t['key'] for t in batch], digest=sha)
            decode(output, batch, record)
            parts.append(files.seal(index, record))
            print(offset+len(batch), len(rows), flush=True)
    print('frozen', files.seal(output/'manifest.json', dict(plan=plan, parts=parts)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder', type=Path)
    cli.add_argument('pin')
    cli.add_argument('--workers', type=int, choices=range(1, 9), default=4)
    args = cli.parse_args()
    run(args.folder.resolve(), args.pin, args.workers)
