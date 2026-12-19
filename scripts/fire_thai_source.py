"""FireSpot-CNX holdout, for local assessment only.

Use python -m scripts.fire_thai_source ROOT [--fetch | --verify]. Select from
image filenames only. Neither split, filename suffix, nor mask availability
may affect the selected view or frame. No operational writes or inference.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import re
import struct
import time
import urllib.request
import zipfile
import zlib

from PIL import Image

from scripts.fire_aus_source import DIRECTORY, SIZE, URL, valid
from scripts.fire_external_fetch import save, sha
from scripts.fire_fresh_source import freeze, require

HOME = '泰国跨区留出-1219'
PLAN = '54ab540ed08eb17d9ac28bc0c6f5675ef452bfd9b33053b11c4930a837bde800'
EXPOSED = '02-01'  # Images and labels from this burn were inspected during discovery.
PATTERN = re.compile(r'MultiNatSmokeDataset/(?:Train|Test)/FireSpot/images/'
                     r'(\d\d)-(\d\d)-(\d{1,2}|tower)-(\d{3,4})-[01]\.jpg')
FIELDS = ('id', 'group', 'area', 'view', 'frame', 'width', 'height', 'sha256')


def directory(root):
    files = ['mirror-directory-0.bin', 'mirror-directory-1.bin',
             'mirror-directory-2.bin', 'mirror-tail.bin']
    raw = b''.join((root/'芬兰无人机原片'/name).read_bytes() for name in files)
    require(sha(raw) == DIRECTORY, 'Unexpected MultiNatSmoke directory')
    start = SIZE-len(raw)

    class Tail(io.BytesIO):
        def seek(self, n, whence=0):
            return super().seek(n-start if not whence else n, whence) + start

        def tell(self):
            return super().tell() + start

    with zipfile.ZipFile(Tail(raw)) as archive:
        return [e for e in archive.infolist()
                if e.filename.startswith(('MultiNatSmokeDataset/Train/FireSpot/',
                                          'MultiNatSmokeDataset/Test/FireSpot/'))
                and e.filename.endswith(('.jpg', '.png'))]


def select(entries):
    views = defaultdict(lambda: defaultdict(list))
    exposed = 0
    for entry in entries:
        if not entry.filename.endswith('.jpg'):
            continue
        match = PATTERN.fullmatch(entry.filename)
        require(match, 'Unexpected FireSpot image name')
        area, fire, view, frame = match.groups()
        group = area+'-'+fire
        if group == EXPOSED:
            exposed += 1
            continue
        views[group][view.zfill(2)].append((int(frame), entry))
    selected, ambiguous = [], 0
    for group, angles in sorted(views.items()):
        require(len(angles) >= 2, 'Insufficient distinct views: '+group)
        order = sorted(angles, key=lambda view: sha((group+'/'+view).encode()))
        for view in order:
            counts = Counter(frame for frame, _ in angles[view])
            # The trailing digit cannot disambiguate tied frames without leakage.
            unique = sorted((f, e) for f, e in angles[view] if counts[f] == 1)
            ambiguous += len(angles[view])-len(unique)
            if view in order[:2]:
                require(unique, 'Selected view has no unambiguous frames')
                frame, entry = unique[(len(unique)-1)//2]
                key = f'th-{group}-{view}-{frame:03d}'
                row = dict(id=key, group=group, area=group[:2], view=view, frame=frame)
                selected.append((row, entry))
    plan = dict(url=URL, directory_sha256=DIRECTORY,
                credit='Pornpholkullapat et al., FireSpot, 2023; Li et al., MultiNatSmoke, 2026',
                usage='internal evaluation only', clock=None, onset=None,
                exposed_group=EXPOSED, excluded_images=exposed, ambiguous_images=ambiguous,
                policy='sha256(group/view) ascending, two views, unique frame lower median',
                rows=[row for row, _ in selected])
    return plan, selected


def members(entries, selected):
    lookup = {e.filename: e for e in entries}
    require(len(lookup) == len(entries), 'Duplicate member path')
    jobs = {}
    for row, entry in selected:
        key = row['id']
        jobs[f'images/{key}.jpg'] = entry
        mask = entry.filename.replace('/images/', '/masks/')[:-4]+'.png'
        if mask in lookup:
            jobs[f'masks/{key}.png'] = lookup[mask]
    return jobs


def retrieve(entry):
    # Some Thai source JPEGs exceed 3 MB. Keep the per-member limit independent
    # of the smaller Australian archive study and never fetch the full ZIP.
    start = entry.header_offset
    end = start+entry.compress_size+512
    require(0 <= start < end < SIZE and entry.compress_type == 8 and
            0 < entry.file_size <= 4_000_000 and end-start <= 4_000_000, 'Unexpected ZIP entry')
    request = urllib.request.Request(URL, headers={'Range': f'bytes={start}-{end}',
                                                   'Accept-Encoding': 'identity'})
    with urllib.request.urlopen(request, timeout=25) as res:
        require(res.status == 206 and res.url.startswith('https://') and
                res.headers.get('Content-Range') == f'bytes {start}-{end}/{SIZE}',
                'Inconsistent range response')
        data = res.read(end-start+2)
    require(len(data) == end-start+1 and data[:4] == b'PK\x03\x04', 'Invalid ZIP header')
    n, extra = struct.unpack_from('<HH', data, 26)
    pos = 30+n+extra
    require(pos <= 512 and data[30:30+n] == entry.filename.encode(), 'Unexpected member name')
    stream = zlib.decompressobj(-15)
    raw = stream.decompress(data[pos:pos+entry.compress_size], entry.file_size+1)
    require(stream.eof and not stream.unused_data and valid(raw, entry), 'Failed ZIP checksum')
    return raw


def collect(out, jobs):
    def download(path):
        entry = jobs[path]
        target = out/path
        if target.is_file() and valid(target.read_bytes(), entry):
            return 'cached'
        for attempt in range(3):
            try:
                raw = retrieve(entry)
            except (OSError, EOFError, HTTPException, ValueError, zlib.error):
                if attempt == 2:
                    return 'failed'
                time.sleep(2**attempt)
            else:
                save(target, raw)
                return 'received'

    counts, failed = Counter(), []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for path, status in zip(jobs, pool.map(download, jobs), strict=True):
            counts[status] += 1
            if status == 'failed':
                failed.append(path)
            if counts.total() % 10 == 0 or counts.total() == len(jobs):
                save(out/'progress.json', dict(counts=counts, failed=failed))
    require(not failed, 'Incomplete transfer. Resume with --fetch.')


def certify(out, plan, jobs):
    """Verify acquisition, never inspect label pixels or remove selected frames."""
    rows, seen = [], set()
    for row in plan['rows']:
        key = row['id']
        image, mask = f'images/{key}.jpg', f'masks/{key}.png'
        jpg = (out/image).read_bytes()
        require(valid(jpg, jobs[image]), 'Image checksum failed: '+key)
        with Image.open(io.BytesIO(jpg)) as im:
            require(im.format == 'JPEG' and im.mode == 'RGB', 'Unexpected image format')
            size = im.size
            pixel_id = sha(im.tobytes())
            require(pixel_id not in seen, 'Duplicate image content: '+key)
            seen.add(pixel_id)
        issue, digest = 'not supplied', None
        if mask in jobs:
            png = (out/mask).read_bytes()
            require(valid(png, jobs[mask]), 'Mask checksum failed: '+key)
            with Image.open(io.BytesIO(png)) as labels:
                require(labels.format == 'PNG', 'Invalid mask format')
                aligned = labels.size == size and labels.mode in ('RGB', 'L')
                labels.verify()  # Checks PNG structure only. Blank masks remain valid.
            issue = None if aligned else 'unsupported mask geometry or encoding'
            digest = sha(png)
        rows.append(dict(**row, width=size[0], height=size[1], sha256=sha(jpg),
                         mask_sha256=digest, mask_issue=issue))
    path = out/'index.json'
    index = dict(plan_sha256=PLAN, rows=rows)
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
        require(re.fullmatch(r'th-\d\d-\d\d-(?:\d\d|tower)-\d{3,4}', key), 'Bad sample id')
        if mask:
            if row['mask_issue'] is not None:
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
    """Yield safe frame metadata and the original JPEG; labels stay private."""
    return _stream(root, pin, False)


def masks(root, pin):
    """Only for scoring frozen predictions. None means unknown, never negative."""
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
