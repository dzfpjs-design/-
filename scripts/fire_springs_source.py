"""Bind both public Springs Fire camera histories to the released FIgLib annotations.

The sample is every archived exposure in [0, 1200] relative camera seconds.
Two views of the same event are development examples, never two independent fires.
"""
import argparse
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
import time

from PIL import Image

from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_fresh import reconcile, yolo
from scripts.fire_fresh_original import compare
from scripts.fire_fresh_source import BASE, catalog, read, require, sha
from scripts.fire_track_truth import LP, OM, RELEASE_LABELS, REVIEWED_IMAGES, WINDOWS


# Public directory text, published image manifest, prior original (clock, SHA) pairs.
MANIFEST = 'ce116cbb21bb1a206815b3739e72a32cd0a085b1a2b3f0fe637d65b9cecb71a6'
PINS = {
    LP: ('f4e3e526fc0bea793027c4505408432a71be1e1aebd28ce4f783469757ad89df',
         'dc631ed859e5244cf1c6c0defc7af4414e858842bcd95ba452561728332ea2b9',
         '63cec7b7312f4f7b307cef65530319c9613b7e4a1bf1b9687a8eda8558538431'),
    OM: ('544e52c57473e52990d73a731b107f12d0048e91abdf1b7a4444f53df972daaf',
         'ec4e0b3e54595e504e84555bf273c72efeff138b873961be9f6ae3ed18f41361',
         '6acf599a895e44176e25670f115f74255c13b516fee870b19bbcdad0174aec20'),
}


def rows(root):
    work = Path(root)/'新增序列/hpwren'
    ledger = read(work/'truth/raw-progress.json')
    for group, (index_pin, images_pin, old_pin) in PINS.items():
        src = work/'truth'/group
        seq = catalog(checked(src/'index.html', index_pin).decode())
        labels = json.loads(checked(src/'labels.json', RELEASE_LABELS[group]))
        published = reconcile(seq, json.loads(checked(src/'images.json', images_pin)), labels)
        known = {t for g, offsets, _ in WINDOWS if g == group for t in offsets}
        times = [t for t in sorted(seq) if 0 <= t <= 1200]
        stamps = {seq[t]['stamp'] for t in times}
        require(len(stamps) == 19 and known.issubset(times), 'Unexpected camera window')
        prior = [r for r in ledger if r['group'] == group and r['stamp'] in stamps]
        old = {r['stamp']: r for r in prior}
        require(len(old) == len(prior) == 9, 'Prior exposure mismatch')
        for selected, pin in ((old, old_pin), ([seq[t]['stamp'] for t in known], REVIEWED_IMAGES[group])):
            pairs = sorted((s, old[s]['digest']) for s in selected)
            require(sha(json.dumps(pairs).encode()) == pin, 'Original photo list changed')
        for offset in times:
            ref = seq[offset]
            stamp = ref['stamp']
            key = sha((group+'/'+ref['name']).encode())+'.jpg'
            original = old.get(stamp)
            if original:
                require(original['path'] == key, 'Original path and capture disagree')
            label = labels.get(str(stamp))
            yield dict(group=group, offset=offset, stamp=stamp, known=offset in known,
                       key=key, href=ref['href'], prior=original,
                       released=published[stamp]['digest'], boxes=yolo(label) if label else None)


def verify(work, item, raw):
    require(0 < len(raw) <= 5_000_000, 'Invalid original length')
    if item['prior']:
        require(item['prior']['digest'] == sha(raw) and item['prior']['bytes'] == len(raw),
                'Changed original')
    released = item['released']
    packed = checked(work/'frames'/(released+'.jpg'), released)
    for blob, size in ((raw, (3072, 2048)), (packed, (1280, 853))):
        with Image.open(BytesIO(blob)) as im:
            require(im.format == 'JPEG' and im.size == size and im.getexif().get(274, 1) == 1,
                    'Different camera geometry')
            im.load()
    _, error = compare(raw, packed)
    require(error < 4., 'Original and released image mismatch')


def download(item):
    import requests
    from urllib.parse import urlsplit
    from urllib.request import getproxies
    require(BASE == 'https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/' and item['group'] in PINS,
            'Unexpected public origin')
    url = BASE+item['group']+'/'+item['href']
    with requests.Session() as session:
        session.trust_env = False  # No ambient credentials.
        proxy = getproxies().get('https')
        if proxy:
            parts = urlsplit(proxy)
            if parts.scheme == 'http' and parts.hostname in ('127.0.0.1','localhost') and parts.port:
                session.proxies = {'https':f'http://127.0.0.1:{parts.port}'}
        for attempt in range(3):
            time.sleep(.5 * 2**attempt)
            try:
                with session.get(url, stream=True, timeout=(8, 24), allow_redirects=False,
                                 headers={'Accept-Encoding':'identity'}) as response:
                    if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                        continue
                    require(response.status_code == 200 and response.headers.get(
                            'Content-Encoding', 'identity') == 'identity',
                            f'Unexpected public response {response.status_code}')
                    length = int(response.headers.get('Content-Length', '0'))
                    require(0 < length <= 5_000_000, 'Unexpected response length')
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        require(len(data)+len(chunk) <= length, 'Overlong response')
                        data.extend(chunk)
                    raw = bytes(data)
                    require(len(raw) == length, 'Incomplete photo')
                    return raw
            except (OSError, requests.RequestException):
                if attempt == 2:
                    raise


def entry(item, raw):
    row = {k:item[k] for k in ('group', 'offset', 'stamp', 'known', 'boxes', 'released', 'key')}
    return dict(row, sha=sha(raw))


def prepare(root, folder):
    work = Path(root)/'新增序列/hpwren'
    folder = Path(folder)
    require(not folder.resolve().is_relative_to(work.resolve()), 'Cannot write to source archive')
    dest = folder/'raw'
    require(not dest.is_symlink(), 'Unexpected output link')
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    counts, record = Counter(), []
    for item in rows(root):
        file = dest/item['key']
        require(not file.is_symlink(), 'Unexpected photo link')
        if file.exists():
            require(file.is_file() and file.stat().st_size <= 5_000_000, 'Oversized photo')
            record.append(entry(item, file.read_bytes()))
            counts['cached'] += 1
            continue
        if item['prior']:
            raw = checked(work/'originals'/file.name, item['prior']['digest'])
            counts['local'] += 1
        else:
            raw = download(item)
            counts['downloaded'] += 1
        verify(work, item, raw)
        store(file, raw)
        record.append(entry(item, raw))
    encoded = json.dumps(record, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(sha(encoded) == MANIFEST, 'Originals differ from locked public images')
    require(not (folder/'source.json').is_symlink(), 'Unexpected source link')
    seal(folder/'source.json', record)
    print(dict(counts), flush=True)


def load(root, folder):
    work = Path(root)/'新增序列/hpwren'
    folder = Path(folder)
    record = json.loads(checked(folder/'source.json', MANIFEST))
    result = []
    for item, ref in zip(rows(root), record, strict=True):
        path = folder/'raw'/item['key']
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 5_000_000,
                'Missing or invalid photo')
        raw = checked(path, ref['sha'])
        require(entry(item, raw) == ref, 'Published label or camera changed')
        verify(work, item, raw)
        info = {k:ref[k] for k in ('group', 'offset', 'stamp', 'sha', 'boxes', 'known')}
        result.append(dict(info, raw=raw))
    require(len({r['sha'] for r in result}) == len(result) == 38, 'Incomplete or duplicated exposures')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    prepare(args.root, args.folder)
    samples = load(args.root, args.folder)
    print('manifest', MANIFEST)
    print('photos', len(samples), 'known', sum(v['known'] for v in samples),
          'multi', sum(len(v['boxes'] or []) > 1 for v in samples),
          'unknown', sum(v['boxes'] is None for v in samples))
