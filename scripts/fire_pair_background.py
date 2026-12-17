"""Create pre-onset controls from the fixed HPWREN test views only.

Use the private corpus root and the directory of the original pair manifests.
Offline by default. --download resumes missing originals through the rate-limited
FIgLib cache. The archive offsets are weak negative labels, not camera-days.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import time

from PIL import Image

from scripts.fire_corpus import BASE, request, sha
from scripts.fire_pair_data import LABELS, catalog, freeze, nearest, station


# Never allow a later experiment or a mistaken working directory to add sites.
INPUTS = {
    'train': 'd7b45bedc51436a792ace669d80ef2b6d2bc2e3563026e7dbc11decfecb8f86c',
    'valid': 'da9f417038519ebfe6c3e5304eabe8a2e047ed587e528a9be104c3133d96fe49',
    'test': '57630e0c41e9e680833257735a3c949ae6cc0eaaf8d0526d07d0fecf111fc6e1',
    'unseen_date': '4ad4d67f88a825851d18a271ccda03f23e39705c2b3bb8ffc5d4e4281ac38bdb',
}
OUTPUT_SHA256 = '6ae314e993ff4c9eda1dc0913cf8ea35847298f7ca31e91b6e5c293cf0b48016'
SIDES = ('current', 'reference')


def checked(path, digest):
    data = path.read_bytes()
    if sha(data) != digest:
        raise ValueError('Changed inputs: ' + path.name)
    return data


def inputs(folder):
    onsets, paths, hashes = {}, set(), set()
    for split, digest in INPUTS.items():
        rows = json.loads(checked(folder/(split+'.json'), digest))
        for row in rows:
            for side in SIDES:
                paths.add(row[side]['file'])
                hashes.add(row[side]['digest'])
            if split == 'test':
                group = row['group']
                start = row['current']['stamp'] - row['t']
                if (station(group) != row['site'] or group[:8] != row['event']
                        or onsets.setdefault(group, start) != start):
                    raise ValueError('Inconsistent test view')
    return onsets, paths, hashes


def select_offsets(frames, onset):
    if any(value['stamp'] - delta != onset for delta, value in frames.items()):
        raise ValueError('Catalog no longer matches test onset')
    # Current frames must stay inside the requested window, even at its edges.
    # A source may miss a minute. Do not invent one or use any future frame.
    available = {k for k in frames if -1500 <= k <= -900}
    for target in range(-1500, -899, 60):
        current = nearest(available, target, 30)
        if current is None:
            continue
        available.remove(current)
        reference = nearest(frames, current - 300, 45)
        if reference is not None:
            yield current, reference


def plan(root, onsets, paths):
    labels = {name: checked(root/'labels'/name, digest) for name, digest in LABELS.items()}
    blocked = set(labels['anshumand-mislabeled_fires.txt'].decode().split())
    omit = set(labels['anshumand-omit_mislabeled.txt'].decode().split())
    boxes = json.loads(labels['all_boxes.json'])
    pairs, files = [], {}
    for group, onset in sorted(onsets.items()):
        site = station(group)
        if group in blocked:
            raise ValueError('Mislabeled view')
        frames = catalog((root/'catalog'/group/'index.html').read_text())
        for t, previous in select_offsets(frames, onset):
            a, b = frames[t], frames[previous]
            keys = [group+'/'+frame['name'][:-4] for frame in (a, b)]
            if any(k in omit or k in boxes for k in keys):
                continue
            refs = ['frames/'+k+'.jpg' for k in keys]
            if paths.intersection(refs):
                raise ValueError('Frame path reused across splits')
            for file, frame in zip(refs, (a, b)):
                files[file] = (BASE+group+'/'+frame['href'], frame['stamp'])
            pairs.append(dict(split='preflight', site=site, group=group, event=group[:8],
                              t=t, dt=a['stamp']-b['stamp'], current=refs[0], reference=refs[1], box=None))
    return pairs, files


def read(root, file, uri, stamp, download):
    path = root/file
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError('Outside corpus')
    if not path.is_file() and not download:
        raise FileNotFoundError(file)
    for attempt in range(3):
        try:
            raw = request(uri, path, jpeg=True)
            break
        except subprocess.CalledProcessError as exc:
            if attempt == 2 or exc.returncode not in (6, 7, 18, 28, 35, 52, 55, 56, 92):
                raise
            time.sleep(2**attempt)
    with Image.open(path) as image:
        return dict(stamp=stamp, file=file, digest=sha(raw), size=list(image.size))


def resolve(pairs, files, hashes):
    result = []
    for item in pairs:
        a, b = (files[item[side]] for side in SIDES)
        if a['digest'] in hashes or b['digest'] in hashes:
            raise ValueError('Frame digest reused across splits')
        if a['size'] != b['size'] or a['digest'] == b['digest']:
            raise ValueError('Incompatible or stale pair')
        dt = a['stamp'] - b['stamp']
        if dt != item['dt'] or not 255 <= dt <= 345 or not -1500 <= item['t'] <= -900:
            raise ValueError('Invalid background timing')
        result.append(dict(item, current=a, reference=b))
    return result


def build(root, folder, download=False):
    onsets, paths, hashes = inputs(folder)
    pairs, sources = plan(root, onsets, paths)
    if set(onsets) != {p['group'] for p in pairs}:
        raise ValueError('Missing pre-onset views')

    def fetch(key):
        return key, read(root, key, *sources[key], download)

    with ThreadPoolExecutor(max_workers=4) as pool:
        files = dict(pool.map(fetch, sorted(sources)))
    result = resolve(pairs, files, hashes)
    encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()
    if sha(encoded) != OUTPUT_SHA256:
        raise ValueError('Preflight originals or sampling changed')
    freeze(folder/'preflight.json', result)
    return result


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    output = build(args.root, args.folder, args.download)
    print('preflight pairs', len(output), 'views', len({r['group'] for r in output}),
          'dates', len({r['event'] for r in output}))
