"""Acquire the published Pyro25 test split from a pinned inventory. No evaluation labels are inferred."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1
from itertools import islice
import os
from pathlib import Path
import re
import sys
from threading import local
import time

from scripts.fire_feature_maps import seal, store
from scripts.fire_onset import require, read, fingerprint, serialize

REVISION = '1fd61ae6bc4ea48038946ef1d4e9e7ef0387fb79'
PROJECT = 'pyronear/wildfires2025'
INVENTORY = 'e95620544eb3ff815b5cbc7fcf688a47696e4dbec49421e8a8aa2ee5884d7533'
SESSION = local()


def manifest(folder):
    data = read(folder/'identities.json')
    require(data['id'] == PROJECT and data['sha'] == REVISION, 'Different publication')
    entries = sorted((item for item in data['siblings'] if item['rfilename'].startswith('Pyro25/')),
                     key=lambda item: item['rfilename'])
    require(fingerprint(serialize(entries)) == INVENTORY, 'Unexpected file inventory')
    return entries


def test_files(folder):
    rows = [v for v in manifest(folder) if '/test/' in v['rfilename']]
    for item in rows:
        require(re.fullmatch(r'Pyro25/(images|labels)/test/[a-zA-Z0-9._-]+\.(jpg|txt)', item['rfilename']),
                'Unexpected input path')
    require(Counter(Path(i['rfilename']).suffix for i in rows) == {'.jpg':536,'.txt':489},
            'Missing test split files')
    return rows


def checked(data, item):
    require(len(data) == item['size'], 'Changed size')
    if 'lfs' in item:
        require(item['lfs']['sha256'] == fingerprint(data), 'Changed object')
    else:
        git = b'blob '+str(len(data)).encode()+b'\0'+data
        require(sha1(git).hexdigest() == item['blobId'], 'Changed Git file')
    return data


def retrieve(url, cap):
    import requests
    if not hasattr(SESSION, 'client'):
        SESSION.client = requests.Session()
    for i in range(4):
        try:
            with SESSION.client.get(url, timeout=(12, 35), stream=True) as response:
                if response.status_code == 429:
                    raise RuntimeError('Source rate limited, resume later')
                response.raise_for_status()
                data = bytearray()
                for piece in response.iter_content(65536):
                    data.extend(piece)
                    require(len(data) <= cap, 'Unexpected server output')
                return bytes(data)
        except requests.RequestException as exc:
            if i == 3:
                raise RuntimeError('Download failed: '+type(exc).__name__) from None
            time.sleep(2**i)


def synchronize(folder, kind):
    require(kind in ('images','labels'), 'Unknown subset')
    if not (folder/'identities.json').exists():
        store(folder/'identities.json', retrieve(
            f'https://huggingface.co/api/datasets/{PROJECT}/revision/{REVISION}?blobs=true', 8_000_000))
    items = [r for r in test_files(folder) if '/'+kind+'/' in r['rfilename']]
    def transfer(item):
        name = item['rfilename']
        path = folder/name
        require(path.resolve().is_relative_to(folder), 'Path outside private archive')
        if path.exists():
            data = checked(path.read_bytes(), item)
        else:
            raw = retrieve(f'https://huggingface.co/datasets/{PROJECT}/resolve/{REVISION}/{name}',
                           item['size']) if item['size'] else b''
            data = checked(raw, item)
            store(path, data)
        return name, fingerprint(data)
    saved = {}
    # Finish intact files on a transient network failure. Never replace a different file.
    with ThreadPoolExecutor(max_workers=4) as pool:
        work = iter(items)
        while batch := list(islice(work, 24)):
            saved.update(pool.map(transfer, batch))
            print(kind, len(saved), len(items), flush=True)
    print(seal(folder/(kind+'.json'), dict(source=INVENTORY, files=saved)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    synchronize(Path(sys.argv[1]).resolve(), sys.argv[2])
