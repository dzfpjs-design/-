"""Filter visually similar archive backgrounds before scoring smoke boxes."""
from pathlib import Path
import argparse
import json
import os

import cv2
import numpy as np

from scripts import fire_feature_maps as files
from scripts.fire_onset import require

SOURCE = '9f6a1b3bd42012a0a245960020248725b6b51ed6f1b0d2098b41676c28db7eae'
LABELS = '8738b1cb9a08fbbd7bb6e66f20a16cf9fcd1c8b97a81364da28fe8de24117fab'
HOME = '匿名烟框-1218'
MIN_NCC = .85
MAX_RMS = 15.


def describe(image):
    # Ignore the outer 5% of a view (including captions).
    require(image.shape == (480, 640), 'Unexpected geometry')
    chip = image[24:-24, 32:-32]
    return cv2.resize(chip, (32, 24), interpolation=cv2.INTER_AREA).ravel().astype(np.float64)


def compare(dev, test):
    def center(x):
        z = x-x.mean(axis=1, keepdims=True)
        return z / np.maximum(1., np.linalg.norm(z, axis=1, keepdims=True))
    match = (center(test) @ center(dev).T).max(1)
    squared = ((test**2).sum(1)[:, None]+(dev**2).sum(1)-2*test@dev.T) / dev.shape[1]
    distance = np.sqrt(np.maximum(squared.min(1), 0))
    return (match >= MIN_NCC) | (distance <= MAX_RMS)


def run(folder):
    cv2.setNumThreads(1)
    rows = json.loads(files.checked(folder/'inputs.json', SOURCE))['rows']
    desc = {}
    for r in rows:
        path = (folder/r['file']).resolve()
        require(path.is_relative_to(folder), 'Image outside archive')
        raw = files.checked(path, r['key'])
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
        desc[r['key']] = describe(image)
    dev, test = [[r['key'] for r in rows if r['edition'] == tag] for tag in ('1.0', '2.0')]
    require(len(desc) == 2919 and len(dev) == 730 and len(test) == 2189, 'Changed set')
    same = compare(*(np.stack([desc[k] for k in group]) for group in (dev, test)))
    close = sorted(k for k, v in zip(test, same, strict=True) if v)
    print('similar', len(close), 'remaining', len(test)-len(close))
    print('split', files.seal(folder/'split.json', dict(source=SOURCE, near=close,
             ncc=MIN_NCC, rms=MAX_RMS, script=files.digest(Path(__file__).read_bytes()))))


if __name__ == '__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    run(cli.parse_args().root.resolve()/HOME)
