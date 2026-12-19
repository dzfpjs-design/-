"""Pinned, read-only AusSmoke study. No training, evidence ingestion or release.

Prepare with python -m scripts.fire_aus_source ROOT [--fetch]. ROOT contains the
previously pinned MultiNatSmoke ZIP directory. An optional --reuse directory
can supply prior sample-<original name> files, subject to identical validation.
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

from scripts.fire_external_fetch import save, sha
from scripts.fire_fresh_source import freeze, require

HOME = '澳洲远景烟羽-1219'
SIZE = 43_677_465_490
URL = ('https://huggingface.co/datasets/hongjinzhao0615/MultiNatSmoke/resolve/'
       '5b7a4e0f7a094d7e27381a5154ad71be99f58137/MultiNatSmokeDataset.zip')
DIRECTORY = '86c3d0ad1efa847d9a43701693e78f2509882189b5b5ec20312906161d173196'
PLAN = 'a39e1a61e93cde267403757aff16a75795cf0bfe5ade91096a1b193783bcc721'
MEMBER = re.compile(r'MultiNatSmokeDataset/(Train|Test)/AuSmoke/(images|masks)/'
                    r'([A-Za-z0-9_]+)_(\d{6})-\+(\d{6})\.(jpg|png)')
# Freeze before any inference. The last three recordings are a separate stratum.
GROUPS = {
    '2024_03_06_05_1fps_370_630_tp_far_distance': ('au01', 'main', 18),
    '2024_03_28_05_1fps_420_840_tp_remote_fire': ('au02', 'main', 18),
    '2024_10_21_06_1fps': ('au03', 'supplement', 18),
    '2024_03_08_11_60spf': ('au04', 'supplement', 8),
    '2024_04_03_05_60spf': ('au05', 'supplement', 8),
}


def directory(root):
    base = root/'芬兰无人机原片'
    files = ['mirror-directory-0.bin', 'mirror-directory-1.bin',
             'mirror-directory-2.bin', 'mirror-tail.bin']
    raw = b''.join((base/name).read_bytes() for name in files)
    require(sha(raw) == DIRECTORY, 'Unexpected MultiNatSmoke directory')
    start = SIZE - len(raw)

    class Tail(io.BytesIO):
        def seek(self, n, whence=0):
            return super().seek(n-start if not whence else n, whence) + start

        def tell(self):
            return super().tell() + start

    with zipfile.ZipFile(Tail(raw)) as archive:
        return [entry for entry in archive.infolist()
                if entry.filename.startswith(('MultiNatSmokeDataset/Train/AuSmoke/',
                                              'MultiNatSmokeDataset/Test/AuSmoke/'))
                and entry.filename.endswith(('.jpg', '.png'))]


def exclusion(name):
    if name in GROUPS:
        return None
    if re.search('SmokeMachine|TEST_RUN_SMOKE|demo_day', name):
        return 'smoke machine, test or demonstration'
    if name.startswith('DJI'):
        return 'aerial or test viewpoint not verified'
    if name.startswith(('20240306_', 'FB867_', 'FB902_', '20241021_')):
        return 'possible same-date fire or second viewpoint'
    if 'Prescribed_Burn' in name or 'FB' in name:
        return 'other burn or viewpoint, distance not established'
    return 'unknown recording identity or distance'


def select(entries):
    pairs = defaultdict(dict)
    for entry in entries:
        match = MEMBER.fullmatch(entry.filename)
        require(match, 'Unexpected AusSmoke member')
        split, channel, group, frame, offset, ext = match.groups()
        key = group, int(frame)
        require(channel not in pairs[key], 'Repeated frame within or across partitions')
        require(ext == ('jpg' if channel == 'images' else 'png'), 'Wrong extension')
        pairs[key][channel] = (split, int(offset), entry)
    grouped = defaultdict(list)
    for (group, frame), pair in pairs.items():
        require(set(pair) == {'images', 'masks'}, 'Missing image or mask')
        split, offset, image = pair['images']
        require((split, offset) == pair['masks'][:2], 'Mismatched mask')
        grouped[group].append((frame, offset, split, image, pair['masks'][2]))
    summary = []
    for group, items in sorted(grouped.items()):
        items.sort()
        require(len({i-d for i, d, *_ in items}) == 1, 'Frame offset changed')
        summary.append(dict(source=group, count=len(items), first=items[0][0], last=items[-1][0],
                            first_offset=items[0][1], splits=Counter(r[2] for r in items),
                            excluded=exclusion(group)))
    rows, jobs = [], []
    for name, (group, cohort, count) in GROUPS.items():
        require(len(grouped[name]) >= count, 'Missing frozen frames for '+name)
        for frame, offset, split, image, mask in grouped[name][:count]:
            key = f'{group}-{frame:06d}'
            rows.append(dict(id=key, group=group, cohort=cohort, frame=frame,
                             offset=offset, source=image.filename, split=split))
            jobs.extend(((f'images/{key}.jpg', image), (f'masks/{key}.png', mask)))
    return dict(url=URL, directory_sha256=DIRECTORY, groups=summary, rows=rows,
                clock=None, onset=None, usage='internal research only',
                credit='Li et al., AusSmoke meets MultiNatSmoke, WACV 2026'), jobs


def valid(raw, entry):
    return len(raw) == entry.file_size and zlib.crc32(raw) == entry.CRC


def retrieve(entry):
    start = entry.header_offset
    end = start + entry.compress_size + 512
    require(0 <= start < end < SIZE and entry.compress_type == 8 and
            0 < entry.file_size <= 4_000_000 and end-start <= 2_000_000, 'Unexpected ZIP entry')
    request = urllib.request.Request(URL, headers={'Range': f'bytes={start}-{end}',
                                                   'Accept-Encoding': 'identity'})
    with urllib.request.urlopen(request, timeout=24) as response:
        require(response.status == 206 and response.url.startswith('https://') and
                response.headers.get('Content-Range') == f'bytes {start}-{end}/{SIZE}',
                'Unexpected range response')
        data = response.read(end-start+2)
    require(len(data) == end-start+1 and data[:4] == b'PK\x03\x04', 'Invalid ZIP header')
    n, extra = struct.unpack_from('<HH', data, 26)
    pos = 30+n+extra
    require(pos <= 512 and data[30:30+n] == entry.filename.encode(), 'Unexpected member name')
    stream = zlib.decompressobj(-15)
    raw = stream.decompress(data[pos:pos+entry.compress_size], entry.file_size+1)
    require(stream.eof and not stream.unused_data and valid(raw, entry), 'Failed ZIP checksum')
    return raw


def collect(out, jobs, reuse=None):
    def download(job):
        name, entry = job
        target = out/name
        if target.is_file() and valid(target.read_bytes(), entry):
            return 'cached'
        if reuse:
            source = reuse/('sample-'+Path(entry.filename).name)
            if source.is_file():
                raw = source.read_bytes()
                if valid(raw, entry):
                    save(target, raw)
                    return 'reused'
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

    totals = Counter()
    missing = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for (name, _), status in zip(jobs, pool.map(download, jobs), strict=True):
            totals[status] += 1
            if status == 'failed':
                missing.append(name)
            if totals.total() % 10 == 0:
                save(out/'progress.json', dict(counts=totals, failed=missing))
    save(out/'progress.json', dict(counts=totals, failed=missing))
    require(not missing, 'Incomplete transfer. Resume with --fetch.')


def inspect(image, mask):
    with Image.open(io.BytesIO(image)) as rgb, Image.open(io.BytesIO(mask)) as labels:
        require(rgb.format == 'JPEG' and rgb.mode == 'RGB' and rgb.size == (3840, 2160),
                'Incorrect source image')
        require(labels.format == 'PNG' and labels.size == rgb.size and labels.mode == 'L',
                'Mask dimensions or encoding differ')
        hist = labels.histogram()
        require(hist[0] and hist[255] and not sum(hist[1:255]), 'Expected nonempty binary mask')
        return sha(rgb.tobytes())


def certify(out, plan, jobs):
    """Do not publish the local index until every pair passes the same checks."""
    members = dict(jobs)
    rows, seen = [], set()
    for source in plan['rows']:
        key = source['id']
        image, mask = f'images/{key}.jpg', f'masks/{key}.png'
        jpg, png = (out/image).read_bytes(), (out/mask).read_bytes()
        require(valid(jpg, members[image]) and valid(png, members[mask]), 'ZIP checksum failed')
        pixels = inspect(jpg, png)
        require(pixels not in seen, 'Repeated image content: '+key)
        seen.add(pixels)
        row = {k: source[k] for k in ('id', 'group', 'cohort', 'frame', 'offset')}
        rows.append(dict(**row, sha256=sha(jpg), mask_sha256=sha(png)))
    index = dict(plan_sha256=PLAN, rows=rows)
    path = out/'index.json'
    if path.exists():
        require(json.loads(path.read_bytes()) == index, 'Local index changed')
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
        require(re.fullmatch(r'au0[1-5]-\d{6}', key), 'Unexpected sample id')
        path = out/'masks'/(key+'.png') if mask else out/'images'/(key+'.jpg')
        data = path.read_bytes()
        expected = row.pop('mask_sha256') if mask else row['sha256']
        require(sha(data) == expected, 'Unexpected sample content: '+key)
        if mask:
            yield key, data
        else:
            yield {k: row[k] for k in ('id', 'group', 'cohort', 'frame', 'offset', 'sha256')}, data


def images(root, pin):
    """Yield metadata and original JPEG bytes only. No masks or paths reach inference."""
    return _stream(root, pin, False)


def masks(root, pin):
    """For offline scoring after predictions have been frozen."""
    return _stream(root, pin, True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--reuse', type=Path)
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument('--fetch', action='store_true')
    modes.add_argument('--verify', action='store_true')
    args = cli.parse_args()
    os.umask(0o077)
    out = args.root/HOME
    plan, jobs = select(directory(args.root))
    for name in ('images', 'masks'):
        (out/name).mkdir(parents=True, exist_ok=True)
    freeze(out/'plan.json', plan)
    require(sha((out/'plan.json').read_bytes()) == PLAN, 'Unrecognized sampling plan')
    if args.fetch:
        collect(out, jobs, args.reuse)
    if args.fetch or args.verify:
        print('verified pairs', len(plan['rows']), 'index', certify(out, plan, jobs))
    else:
        print('planned pairs', len(plan['rows']), 'plan', PLAN)


if __name__ == '__main__':
    main()
