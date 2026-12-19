"""Restore the pinned MultiNatSmoke ZIP directory only. Offline unless --fetch."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import urllib.request

from scripts.fire_aus_source import DIRECTORY, SIZE, URL
from scripts.fire_external_fetch import save, sha
from scripts.fire_fresh_source import require

CACHE = '芬兰无人机原片'
PARTS = (
    ('mirror-directory-0.bin', 12_000_000, '1ea5d2b9bcb1f3e95f8b86baaed5df42c8f56a153f56bbbb6b233450ba3123f5'),
    ('mirror-directory-1.bin', 12_000_000, '234a504c817dbfd0d2a480f02bf78ce033afc641b9b651c37632a572c19b1779'),
    ('mirror-directory-2.bin', 3_989_112, 'b4c7ed55cadfcf53b43761ee0fb02942e9015f024ec5ee3b03616f854df2a1fb'),
    ('mirror-tail.bin', 65_536, '270766140df924cd7ebce7e7914d1c5d8c58fc1ed50d46578553000ce2cd3a08'),
)


def _range(start, length):
    end = start+length-1
    require(0 < length <= 12_000_000 and SIZE-28_054_648 <= start <= end < SIZE,
            'Outside the archive directory')
    request = urllib.request.Request(URL, headers={'Range': f'bytes={start}-{end}',
                                                   'Accept-Encoding': 'identity'})
    with urllib.request.urlopen(request, timeout=45) as res:
        require(res.status == 206 and res.url.startswith('https://') and
                res.headers.get('Content-Range') == f'bytes {start}-{end}/{SIZE}' and
                res.headers.get('Content-Length', str(length)) == str(length) and
                res.headers.get('Content-Encoding', 'identity') == 'identity',
                'Refusing full or inconsistent ZIP response')
        data = res.read(length+1)
    require(len(data) == length, 'Truncated or oversized ZIP range')
    return data


def _cached(path, length):
    if path.is_file() and path.stat().st_size == length:
        with path.open('rb') as local:
            return local.read(length+1)
    return b''


def restore(root, *, archive=None, cache=None, fetch=False):
    require(sum((archive is not None, cache is not None, fetch)) <= 1, 'Choose one source')
    if archive is not None:
        require(archive.is_file() and archive.stat().st_size == SIZE, 'Unexpected archive size')
    if cache is not None and (cache/CACHE).is_dir():
        cache = cache/CACHE
    dest = root/CACHE
    start = SIZE-sum(length for _, length, _ in PARTS)
    digest = sha256()
    for name, length, expected in PARTS:
        target = dest/name
        raw = _cached(target, length)
        if sha(raw) != expected:
            if archive is not None:
                with archive.open('rb') as local:
                    local.seek(start)
                    raw = local.read(length)
            elif cache is not None:
                raw = _cached(cache/name, length)
            elif fetch:
                raw = _range(start, length)
            else:
                raise ValueError('Missing or invalid '+name+'. Use --archive, --cache or --fetch.')
            require(len(raw) == length and sha(raw) == expected, 'Bad directory segment: '+name)
            dest.mkdir(parents=True, exist_ok=True)
            save(target, raw)
        digest.update(raw)
        start += length
    require(digest.hexdigest() == DIRECTORY, 'Combined directory checksum failed')
    return DIRECTORY


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path, help='Research root used by fire_aus_source and fire_thai_source')
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--archive', type=Path, help='Local MultiNatSmokeDataset.zip')
    mode.add_argument('--cache', type=Path, help='Existing directory cache or research root')
    mode.add_argument('--fetch', action='store_true', help='Request only missing or invalid ranges')
    args = cli.parse_args()
    os.umask(0o077)
    print('directory', restore(args.root, archive=args.archive, cache=args.cache, fetch=args.fetch))
