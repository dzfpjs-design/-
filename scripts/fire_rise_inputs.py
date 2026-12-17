"""High resolution past-only fixed-camera foreground for early smoke research."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np

from scripts import fire_plume_inputs as plume
from scripts.fire_focus_scan import source
from scripts.fire_onset import fingerprint, lock, read, require, serialize

W, H, C = 1536, 1024, 8
LAGS = ((60, 20, 122), (180, 123, 240), (330, 241, 440))


def history(seq, k):
    current = seq[k]
    used = {current['digest']}
    picks = []
    for center, low, high in LAGS:
        possible = []
        for j in range(k-1, -1, -1):
            frame = seq[j]
            age = current['stamp'] - frame['stamp']
            if age > high:
                break
            if (low <= age and frame['group'] == current['group'] and frame['site'] == current['site']
                    and frame['size'] == current['size'] and frame['digest'] not in used):
                possible.append((abs(age-center), j))
        if not possible:
            return []
        j = min(possible)[1]
        used.add(seq[j]['digest'])
        picks.append(j)
    return picks


def decode(root, row):
    path = (root / row['file']).resolve()
    require(path.is_relative_to(root.resolve()), 'Image outside archive')
    data = path.read_bytes()
    require(fingerprint(data) == row['digest'], 'Camera frame changed')
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(image is not None and list(image.shape[1::-1]) == row['size'], 'Wrong geometry')
    image = cv2.resize(image, (W, H), interpolation=cv2.INTER_AREA)
    y = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    blue = cv2.subtract(image[:, :, 0], image[:, :, 2], dtype=cv2.CV_16S)
    return y, blue, cv2.resize(y, (W//2, H//2), interpolation=cv2.INTER_AREA)


def quantize(a, gain):
    return cv2.addWeighted(a, gain, a, 0., 128., dtype=cv2.CV_8U)


def residual(now, prev):
    delta = cv2.subtract(now, prev, dtype=cv2.CV_32F)
    # Correct wide-area changes in light without learning a fixed skyline.
    drift = cv2.resize(delta, (24, 16), interpolation=cv2.INTER_AREA)
    drift = cv2.GaussianBlur(drift, (3, 3), 0)
    delta -= cv2.resize(np.clip(drift, -35, 35), (W, H))
    return cv2.blur(delta, (3, 3))


def texture(gray):
    return cv2.blur(cv2.absdiff(gray, cv2.blur(gray, (7, 7))), (7, 7))


def foreground(current, past):
    y, blue, half = current
    shifts = [plume.translate(prev[2], half) for prev in past]
    if any(v is None for v in shifts):
        return None
    def warp(a, shift, fill):
        return cv2.warpAffine(a, np.float32([[1, 0, 2*shift[0]], [0, 1, 2*shift[1]]]), (W, H),
                              dst=fill.copy(), borderMode=cv2.BORDER_TRANSPARENT)
    old = [warp(item[0], shift, y) for item, shift in zip(past, shifts, strict=True)]
    deltas = [residual(y, value) for value in old]
    old_blue = warp(past[-1][1], shifts[-1], blue)
    detail = texture(y)
    loss = cv2.subtract(texture(old[-1]), detail, dtype=cv2.CV_16S)
    return cv2.merge([y, quantize(blue, 2), quantize(detail, 7),
                      *(quantize(d, 5) for d in deltas), quantize(loss, 10),
                      quantize(residual(blue, old_blue), 8)])


def blind(row):
    return {k: row[k] for k in ('group', 'site', 'size', 'file', 'digest', 'stamp')}


def identity(sequence):
    return fingerprint(serialize([blind(x) for x in sequence]))


def encoded(seq, src, start=0):
    cache = {}
    for i in range(start, len(seq)):
        row = seq[i]
        cache = {k: v for k, v in cache.items() if row['stamp'] - seq[k]['stamp'] <= 440}
        ids = history(seq, i)
        for j in [i, *ids]:
            if j not in cache:
                cache[j] = decode(src, seq[j])
        image = foreground(cache[i], [cache[j] for j in ids]) if ids else None
        record = dict(key=row['digest'], refs=[seq[j]['digest'] for j in ids],
                      status='ok' if image is not None else ('unstable' if ids else 'history'))
        yield record, image


def save_group(seq, src, dest):
    index = dest/(identity(seq)+'.json')
    if index.exists():
        saved = read(index)
        require([e['key'] for e in saved] == [x['digest'] for x in seq], 'Sequence changed')
        for r, item in zip(seq, saved, strict=True):
            require(plume.file_sha(src/r['file']) == item['key'], 'Changed source')
            if item['status'] == 'ok':
                require(plume.file_sha(dest/(item['key']+'.bin')) == item['sha'], 'Cache changed')
        return saved
    records = []
    for item, frame in encoded(seq, src):
        if frame is not None:
            require(frame.shape == (H, W, C) and frame.dtype == np.uint8, 'Bad tensor')
            blob = memoryview(frame).cast('B')
            path = dest/(item['key']+'.bin')
            temp = path.with_suffix('.part')
            temp.write_bytes(blob)
            temp.replace(path)
            item['sha'] = fingerprint(blob)
        records.append(item)
    lock(index, records)
    return records


def build(root, dest, key, workers):
    require(key in ('train', 'valid'), 'Only development pixels may be cached here')
    src, rows = source(root, key)
    seqs = plume.partition([blind(r) for r in rows])
    folder = dest/key
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock(folder/'schema.json', spec(rows))
    cv2.setNumThreads(1)
    index = {}
    with ThreadPoolExecutor(workers) as pool:
        jobs = [pool.submit(save_group, s, src, folder) for s in seqs]
        for i, job in enumerate(as_completed(jobs), 1):
            index.update({row['key']: row for row in job.result()})
            if i % 10 == 0:
                print(key, i, len(seqs), flush=True)
    result = [index[r['digest']] for r in rows]
    lock(folder/'index.json', result)
    print(key, Counter(v['status'] for v in result), flush=True)


def spec(rows):
    return dict(schema=plume.file_sha(Path(__file__)), version=cv2.__version__,
                sources=identity(rows), dependency=plume.file_sha(Path(plume.__file__)))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('--workers', type=int, default=12)
    args = p.parse_args()
    for key in ['valid', 'train']:
        build(args.root, args.out, key, args.workers)
