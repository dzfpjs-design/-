"""Sealed camera-only novelty proposals. Original order, including missing observations."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import sys

import cv2
import numpy as np
from scripts import fire_scene_memory as memory, fire_motion_frames as clips
from scripts.fire_native_windows import DEV
from scripts.fire_onset import read, require, fingerprint, serialize

REPLAY = ('timeline', 'fresh', 'extra', 'clear', 'watch', *clips.shift.PARTS, 'reserved')
seal = clips.maps.seal
BLOCK = 120


def protocol():
    from scripts import fire_native_windows
    return dict(code=[fingerprint(Path(module.__file__).read_bytes())
                      for module in (memory, fire_native_windows, clips, clips.source, sys.modules[__name__])],
                cv=cv2.__version__, numpy=np.__version__)


def frame(src, item):
    path = (src/item['file']).resolve()
    require(path.is_relative_to(src.resolve()), 'Untrusted file')
    raw = clips.maps.checked(path, item['digest'])
    gray = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_4)
    w, h = item['size']
    require(gray is not None and gray.shape == ((h+3)//4, (w+3)//4), 'Unexpected image size')
    return cv2.resize(gray, (memory.WIDTH, round(h*memory.WIDTH/w)), interpolation=cv2.INTER_AREA)


def batch(job):
    src, seq, out, take, plan = job
    cv2.setNumThreads(1)
    scene = memory.Scene()
    entries = [scene.observe((r['group'], tuple(r['size'])), r['stamp'], r['digest'], frame(src, r))
               for r in seq]
    data = entries[-take:]
    return seal(out, dict(plan=plan, rows=data)), Counter(e['state'] for e in data)


def blocks(root, dest, parts):
    seen = set()
    for part in parts:
        src, rows = clips.dataset(root, part)
        require(not seen.intersection(r['digest'] for r in rows), 'Original duplicated between sets')
        seen.update(r['digest'] for r in rows)
        i = 0
        for seq in clips.source.partition(rows):
            for j in range(0, len(seq), BLOCK):
                segment = seq[max(0, j-memory.HISTORY):j+BLOCK]
                take = min(BLOCK, len(seq)-j)
                yield part, src, segment, dest/part/f'{i:04d}.json', take
                i += 1


def jobs(root, dest, parts):
    spec = protocol()
    for part, src, seq, path, take in blocks(root, dest, parts):
        key = fingerprint(serialize([spec, part, seq, take]))
        yield src, seq, path, take, key


def build(root, dest, parts, workers):
    mode = 'development' if parts == DEV else 'playback'
    queue = list(jobs(root, dest, parts))
    counts = Counter()
    plan = {}
    with ProcessPoolExecutor(workers) as pool:
        for job, (pin, total) in zip(queue, pool.map(batch, queue), strict=True):
            plan[str(job[2].relative_to(dest))] = pin
            counts.update(total)
            if len(plan) % 20 == 0:
                print(len(plan), len(queue), sum(counts.values()), flush=True)
    print(dict(counts), seal(dest/(mode+'.json'), dict(plan=plan, counts=counts)))


def collect(root, dest, parts, pin):
    mode = 'development' if parts == DEV else 'playback'
    saved = read(dest/(mode+'.json'), pin)
    remaining = dict(saved['plan'])
    counts = Counter()
    for _, seq, path, take, key in jobs(root, dest, parts):
        data = read(path, remaining.pop(str(path.relative_to(dest))))
        require(data['plan'] == key, 'Changed sources or protocol')
        for i, (r, row) in enumerate(zip(seq[-take:], data['rows'], strict=True), len(seq)-take):
            refs = row['refs']
            prior = [s['digest'] for s in seq[max(0, i-len(refs)):i]][::-1]
            require(r['digest'] == row['key'] and prior == refs and len(refs) <= memory.HISTORY,
                    'Changed image sequence')
            counts.update([row['state']])
            yield path.parent.name, r, row
    require(counts == saved['counts'] and not remaining, 'Incomplete evaluation')


if __name__ == '__main__':
    os.umask(0o077)
    _, src, home, split, n = sys.argv
    build(Path(src).resolve(), Path(home).resolve(), {'dev': DEV, 'run': REPLAY}[split], int(n))
