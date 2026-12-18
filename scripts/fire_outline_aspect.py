"""Paired diagnostic for native frames, proportional downsampling and detector exports."""
import argparse
import csv
from io import StringIO
import os
from pathlib import Path

import cv2
import numpy as np

from scripts import fire_outline_independent as scan
from scripts.fire_onset import read, require, fingerprint

MANIFEST = '5e20f07eb72942f54834b6e602aa70a9ec947be1a9283724b37ba3f47617401c'
EXTERNAL = 'b153a0560663f7771cf7ad35d40ae2ba1fa44e2cfad78252e59db6a016c25deb'
METHODS = ('original', 'wide', 'square')


def proportional(original, square):
    h, w = original.shape[:2]
    require((w, h) in ((1280, 720), (1920, 1080)) and square.shape[:2] == (640, 640), 'Wrong dimensions')
    distorted = cv2.resize(original, (640, 640), interpolation=cv2.INTER_AREA)
    mismatch = cv2.mean(cv2.absdiff(square, distorted))
    require(np.mean(mismatch[:3]) < 8., 'Source and square image differ')
    return cv2.resize(original, (640, 360), interpolation=cv2.INTER_AREA)


def run(root):
    src = root/'弱烟原幅-1218'
    primary = root/scan.FOLDER
    home = root/'首烟轮廓/外部单帧'
    dest = home/'原幅'
    old = read(home/'score.json', EXTERNAL)
    previous = read(home/'predictions.json', old['predictions'])
    initial = read(home/'plan.json', previous['plan'])
    require(initial['scripts'] == [fingerprint(Path(f).read_bytes()) for f in
            (scan.__file__, scan.smoke_detector.__file__, scan.detail.__file__, scan.single.__file__)]
            and initial['cv'] == cv2.__version__ and initial['runtime'] == scan.onnxruntime.__version__,
            'Changed detector implementation')
    model = scan.smoke_detector.SmokeDetector(os.environ['GA_SMOKE_PRIMARY_ONNX'],
               os.environ['GA_SMOKE_SECONDARY_ONNX'], primary_sha256=initial['primary'],
               secondary_sha256=initial['secondary'])
    raw = scan.files.checked(src/'manifest.csv', MANIFEST)
    index = {r['path']: r['sha256'] for r in csv.DictReader(StringIO(raw.decode()))}
    spec = scan.files.seal(dest/'plan.json', dict(source=MANIFEST, paired=EXTERNAL, formats=list(METHODS),
                                                code=fingerprint(Path(__file__).read_bytes())))
    rows, labels = [], []
    for meta, exposure in zip(scan.samples(primary), previous['rows'], strict=True):
        group, stem, key, data, pair, tag, tag_sha = meta
        require((group, key, stem) == (exposure['group'], exposure['key'], exposure['frame']), 'Wrong frame')
        if pair:
            continue
        name = Path(group).name+'/'+stem+'.jpg'
        digest = index.pop(name)
        source = scan.files.checked(src/name, digest)
        resized = proportional(scan.smoke_detector._decode(source), scan.smoke_detector._decode(data))
        ok, encoded = cv2.imencode('.png', resized)
        require(ok, 'Invalid resampling')
        checkpoint = dest/Path(group).name/(stem+'.json')
        if not checkpoint.exists():
            scan.files.seal(checkpoint, dict(plan=spec, key=key, version=digest,
                            estimates=dict(original=scan.infer(model, source),
                                           wide=scan.infer(model, encoded.tobytes()), square=exposure)))
        record = read(checkpoint)
        require((record['plan'], record['key'], record['version']) == (spec, key, digest)
                and record['estimates']['square'] == exposure, 'Unmatched input')
        rows.append(record)
        labels.append((group, tag, tag_sha))
    require(not index and len(rows) == 41, 'Missing counterpart')
    path = dest/'predictions.json'
    pin = scan.files.seal(path, rows)
    details = []
    for item, (group, tag, sha) in zip(read(path, pin), labels, strict=True):
        targets = scan.boxes(scan.files.checked(primary/tag, sha))
        values = {k: scan.evaluate(item['estimates'][k], targets) for k in METHODS}
        details.append(dict(group=group, key=item['key'], metrics=values))
    for g in scan.GROUPS[:2]:
        for fmt in METHODS:
            print(Path(g).name, fmt, {k: [sum(r['metrics'][fmt][k][m] for r in details if r['group'] == g)
                  for m in ('proposed', 'inside', 'located')] for k in ('primary', 'secondary', 'assisted')})
    print(scan.files.seal(dest/'score.json', dict(predictions=pin, rows=details)))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    run(parser.parse_args().root.resolve())
