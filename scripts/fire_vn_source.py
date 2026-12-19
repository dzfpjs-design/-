"""Offline WSDataset holdout. Select from source names before joining masks.

python -m scripts.fire_vn_source ROOT [--fetch | --verify]
The numbered segments are not independent fires. Source indices are not seconds.
"""
import argparse
from collections import Counter, defaultdict
import io
import json
import os
from pathlib import Path
import re
import zipfile

from PIL import Image

from scripts.fire_aus_source import DIRECTORY, SIZE, URL, valid
from scripts.fire_external_fetch import save, sha
from scripts.fire_fresh_source import freeze, require
from scripts.fire_multinat_directory import CACHE, PARTS
from scripts.fire_thai_source import collect, members

HOME = '越南连续留出-1219'
PLAN = 'd000108897eb41b8c6caf3de65028c8181fb9e556d2ca151c0b31f04e3a48a4a'
# CRC inventory of the 41 prior WSDataset-v7 resized images (sequences 01 and 68).
PRIOR = 'ef905ac5a9b07178b00187b8a3bec8c71b67a6109305f72dcc312906f4f2d560'
TEST = 'MultiNatSmokeDataset/Test/WSDataset/images/'
TRAIN = 'MultiNatSmokeDataset/Train/WSDataset/images/'
CAMERAS = {
    'cam04': re.compile(r'(?:smoke_(\d+)_)?frame_camera_4_12_07_2022_15_03_00_(\d+)\.jpg'),
    'cam16': re.compile(r'(?:smoke_(\d+)_)?smoke_(\d+)_camera_16preset_2_08-15-2022-11h19m40s\.jpg'),
}
SEGMENTS = {'cam04': ('30', '45', '60'), 'cam16': ('65', '66', '67')}
FIELDS = ('id', 'group', 'window', 'frame', 'camera', 'width', 'height', 'sha256')


def directory(root):
    raw = b''.join((root/CACHE/name).read_bytes() for name, _, _ in PARTS)
    require(sha(raw) == DIRECTORY, 'Unexpected MultiNatSmoke directory')
    start = SIZE-len(raw)

    class Tail(io.BytesIO):
        def seek(self, n, whence=0):
            return super().seek(n-start if not whence else n, whence) + start

        def tell(self):
            return super().tell() + start

    with zipfile.ZipFile(Tail(raw)) as archive:
        return [e for e in archive.infolist()
                if e.filename.startswith((TRAIN, TEST, TEST.replace('/images/', '/masks/')))
                and e.filename.endswith(('.jpg', '.png'))]


def windows(numbers):
    """Three equally spaced centres, earlier tie-break. Reserve room for later windows."""
    available = set(numbers)
    starts = sorted(f for f in available if all(f+j in available for j in (1, 2, 3)))
    latest = []
    for frame in reversed(starts):
        if not latest or frame+4 <= latest[-1]:
            latest.append(frame)
            if len(latest) == 3:
                break
    chosen = []
    count = len(latest)
    for i, limit in enumerate(reversed(latest)):
        first, span = min(available), max(available)-min(available)+1
        candidates = [f for f in starts if f <= limit and (not chosen or f >= chosen[-1]+4)]
        chosen.append(min(candidates, key=lambda f: abs(2*count*(f-first+2)-(2*i+1)*span)))
    return chosen


def inventory(entries):
    previous = set()
    excluded = Counter()
    by_camera = defaultdict(list)
    for entry in entries:
        if not entry.filename.startswith((TRAIN, TEST)):
            continue
        name = entry.filename.rsplit('/', 1)[1]
        for camera, pattern in CAMERAS.items():
            match = pattern.fullmatch(name)
            if match:
                clip, number = match.groups()
                require(bool(clip) == entry.filename.startswith(TEST), 'Unexpected split')
                by_camera[camera].append((clip, int(number), entry))
                break
        else:
            # Suppress both full recordings, including frames absent from prior scoring.
            excluded['vlc' if '_vlc-' in name else 'unidentified'] += 1
            if name.startswith('smoke_01_frame_') or re.match(r'smoke_000(?:0\d|1[0-4])_vlc-', name):
                previous.add(entry.CRC)
    digest = sha(','.join(f'{n:08x}' for n in sorted(previous)).encode())
    require(digest == PRIOR, 'Prior recording inventory changed')
    return by_camera, previous, excluded


def select(entries):
    by_camera, previous, excluded = inventory(entries)
    selected, segments = [], []
    for camera, clips in SEGMENTS.items():
        source = by_camera[camera]
        if any(e.CRC in previous for _, _, e in source):
            excluded[camera+' overlaps prior material'] = len(source)
            continue
        require(len({n for _, n, _ in source}) == len(source), 'Ambiguous source frame')
        for clip in clips:
            group = camera+'-'+clip
            frames = {n: e for c, n, e in source if c == clip}
            starts = windows(frames)
            segments.append(dict(group=group, available=len(frames), starts=starts,
                                 shortfall=None if len(starts) == 3 else 'insufficient consecutive frames'))
            for window, start in enumerate(starts, 1):
                for frame in range(start, start+4):
                    key = f'vn-{group}-w{window}-{frame:06d}'
                    row = dict(id=key, group=group, window=window, frame=frame, camera=camera)
                    selected.append((row, frames[frame]))
    plan = dict(url=URL, directory_sha256=DIRECTORY, prior_crc_sha256=PRIOR,
                credit='Vu et al., WSDataset; Li et al., MultiNatSmoke, WACV 2026',
                usage='internal evaluation only', clock=None, onset=None,
                excluded=excluded, segments=segments, rows=[r for r, _ in selected])
    return plan, selected


def certify(out, plan, jobs):
    """Freeze all selected inputs. Check PNG headers and integrity without decoding labels."""
    rows, seen = [], set()
    for row in plan['rows']:
        key = row['id']
        image, mask = f'images/{key}.jpg', f'masks/{key}.png'
        jpg = (out/image).read_bytes()
        require(valid(jpg, jobs[image]), 'Image checksum failed: '+key)
        with Image.open(io.BytesIO(jpg)) as im:
            require(im.format == 'JPEG' and im.mode == 'RGB', 'Unexpected image format')
            size = im.size
            pixels = sha(im.tobytes())
            require(pixels not in seen, 'Duplicate image content: '+key)
            seen.add(pixels)
        digest = None
        if mask in jobs:
            png = (out/mask).read_bytes()
            require(valid(png, jobs[mask]), 'Mask checksum failed: '+key)
            with Image.open(io.BytesIO(png)) as labels:
                require(labels.format == 'PNG' and labels.mode == 'L' and labels.size == size,
                        'Unexpected mask format or dimensions: '+key)
                labels.verify()
            digest = sha(png)
        rows.append(dict(**row, width=size[0], height=size[1], sha256=sha(jpg), mask_sha256=digest))
    index = dict(plan_sha256=PLAN, rows=rows)
    path = out/'index.json'
    if path.exists():
        require(json.loads(path.read_bytes()) == index, 'Changed local index')
    else:
        save(path, index)
    return sha(path.read_bytes())


def _stream(root, pin, mask):
    out = root/HOME
    raw = (out/'index.json').read_bytes()
    require(sha(raw) == pin, 'Untrusted local index')
    index = json.loads(raw)
    require(index['plan_sha256'] == PLAN == sha((out/'plan.json').read_bytes()),
            'Changed sampling plan')
    for row in index['rows']:
        key = row['id']
        require(re.fullmatch(r'vn-cam(?:04|16)-\d\d-w[123]-\d{6}', key), 'Bad sample id')
        if mask:
            if row['mask_sha256'] is None:
                yield key, None
                continue
            png = (out/'masks'/(key+'.png')).read_bytes()
            require(sha(png) == row['mask_sha256'], 'Changed mask: '+key)
            yield key, png
        else:
            jpg = (out/'images'/(key+'.jpg')).read_bytes()
            require(sha(jpg) == row['sha256'], 'Changed image: '+key)
            yield {k: row[k] for k in FIELDS}, jpg


def images(root, pin):
    """Yield the public frame fields and JPEG bytes. No labels or paths."""
    return _stream(root, pin, False)


def masks(root, pin):
    """Score only after predictions are frozen. Missing labels are unknown."""
    return _stream(root, pin, True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--fetch', action='store_true')
    mode.add_argument('--verify', action='store_true')
    args = cli.parse_args()
    os.umask(0o077)
    out = args.root/HOME
    for channel in ('images', 'masks'):
        (out/channel).mkdir(parents=True, exist_ok=True)
    entries = directory(args.root)
    plan, selected = select(entries)
    freeze(out/'plan.json', plan)
    require(sha((out/'plan.json').read_bytes()) == PLAN, 'Unexpected sampling plan')
    jobs = members(entries, selected)
    if args.fetch:
        collect(out, jobs)
    if args.fetch or args.verify:
        print('verified images', len(selected), 'index', certify(out, plan, jobs))
    else:
        print('selected images', len(selected), 'plan', PLAN)


if __name__ == '__main__':
    main()
