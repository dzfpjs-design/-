"""Archive only the validation JPEGs of NEMO v1, with first-receipt integrity records."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from itertools import islice
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote

from PIL import Image
from scripts.fire_onset import read, require, fingerprint
from scripts.fire_pyro25_archive import retrieve, store, seal

INDEX = '18b3db3d61682752c2c9c72d3e864e8057755a178db1f650c778215844a63bea'
LABELS = '11bad21a82397517c2a8c53083578e49364404d5efb0c8716212bb1a40b20a66'
ORIGIN = 'https://www.kaggle.com/api/v1/datasets/download/werus23/nevada-smoke-detection-data/'
LIST = ('https://www.kaggle.com/api/v1/datasets/list/werus23/nevada-smoke-detection-data'
        '?datasetVersionNumber=1&pageSize=200')
AUTHOR = ('https://raw.githubusercontent.com/SayBender/Nemo/a2e5576fec00ea0c0532cb4c81040ba388e54097'
          '/dataset/density/dg/annotations/annotation_val.json')


def prepare(home, mirror=None):
    def fetch(name, url):
        return (mirror/name).read_bytes() if mirror else retrieve(url, 2_000_000)

    files = {}
    token = ''
    for i in range(1, 16):
        path = 'kaggle-v1-files.json' if i == 1 else f'v1-page-{i}.json'
        url = LIST+('&pageToken='+quote(token, safe='') if token else '')
        page = json.loads(fetch(path, url))
        rows = page['datasetFiles']
        token = page.get('nextPageToken') or ''
        require(not page.get('hasErrorMessage') and bool(token) == (i < 15)
                and len(rows) == (200 if i < 15 else 137), 'Incomplete NEMO listing')
        for row in rows:
            name = row['name']
            require(name not in files, 'Duplicate NEMO entry')
            files[name] = row['totalBytes']
    raw = json.dumps(files, sort_keys=True, indent=1).encode()
    require(fingerprint(raw) == INDEX, 'NEMO version differs')
    labels = fetch('kaggle-v1-annotation_val.json', source('annotation_val.json'))
    author = fetch('github/dataset/density/dg/annotations/annotation_val.json', AUTHOR)
    require(fingerprint(labels) == LABELS and labels == author, 'Different author labels')
    store(home/'v1-files-joined.json', raw)
    store(home/'kaggle-v1-annotation_val.json', labels)


def source(name):
    return ORIGIN+quote(name, safe='')+'?datasetVersionNumber=1'


def inventory(home):
    index = read(home/'v1-files-joined.json', INDEX)
    valid = {name:size for name, size in index.items() if name.startswith('val_images/')}
    require(len(valid) == 250 and sum(valid.values()) == 112599623 and
            all(re.fullmatch(r'val_images/[0-9A-Za-z_.-]+_FR-?[0-9]+\.jpg', k)
                and 0 < v <= 1000000 for k, v in valid.items()), 'Invalid validation inventory')
    return valid


def record(home, name, size):
    target = home/name
    pin = target.with_suffix('.receipt')
    require(target.resolve().is_relative_to(home) and pin.resolve().is_relative_to(home),
            'Invalid destination')
    old = read(pin) if pin.exists() else None
    # A missing receipt always requires a fresh download, including an interrupted first write.
    raw = target.read_bytes() if old and target.exists() else retrieve(source(name), size)
    require(len(raw) == size, 'Publication changed or truncated')
    with Image.open(BytesIO(raw), formats=('JPEG',)) as frame:
        require(120 <= min(frame.size) <= max(frame.size) <= 8192, 'Unexpected dimensions')
        frame.load()
        entry = dict(name=name, bytes=size, sha=fingerprint(raw), size=list(frame.size))
    require(not old or old == entry, 'Image differs from first receipt')
    store(target, raw)
    seal(pin, entry)
    return entry


def synchronize(home):
    files = inventory(home)
    it = iter(sorted(files))
    results = []
    with ThreadPoolExecutor(3) as pool:
        while batch := list(islice(it, 15)):
            results.extend(pool.map(lambda k: record(home, k, files[k]), batch))
            print(len(results), len(files), flush=True)
    print(seal(home/'validation.json', dict(index=INDEX, rows=results)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    home = Path(sys.argv[1]).resolve()
    if len(sys.argv) > 2:
        require(sys.argv[2] == '--prepare' and len(sys.argv) in (3, 4), 'Expected --prepare [MIRROR]')
        prepare(home, Path(sys.argv[3]) if len(sys.argv) == 4 else None)
    synchronize(home)
