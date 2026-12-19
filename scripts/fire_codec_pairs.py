"""Build paired inputs using the watch decoder. Only previously opened research manifests."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

from scripts.fire_bench import checksum, _read
from scripts.fire_feature_maps import seal, store, checked
from scripts.fire_fine_data import PINS, manifest
from scripts.fire_gateway_keyframes import OPTIONS, keyframe
from scripts.fire_prior_cues import require

PARTS = ('train', 'valid', 'timeline')


def split(parts):
    seen = set()
    for name in PARTS:
        rows = parts[name]
        require(len({r['digest'] for r in rows}) == len(rows) and rows)
        identity = {(k, r[k]) for r in rows for k in ('site', 'event', 'group', 'digest')}
        require(not seen.intersection(identity))
        seen.update(identity)


def source(root):
    parts = {name:manifest(root/'烟羽专用训练/history', name) for name in PARTS}
    split(parts)
    return parts


def pair(folder, root, sample):
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    from scripts.fire_gateway_detail import render
    raw = _read(root, dict(file=sample['file'], sha256=sample['digest']))
    with Image.open(BytesIO(raw)) as image:
        require(list(image.size) == sample['size'] and 0 < image.width*image.height <= 16000000)
        rgb = image.convert('RGB')
    coded, packet = keyframe(rgb)
    plain, _ = render(rgb, 'normal')
    watch = picture(coded)
    with Image.open(BytesIO(watch)) as a, Image.open(BytesIO(plain)) as b:
        require(a.size == b.size)
        size = list(a.size)
    return dict(digest=sample['digest'], size=size, packet=packet, **{
        label:store(folder/(sample['digest']+'.'+label+'.jpg'), jpeg)
        for label,jpeg in [('plain',plain),('watch',watch)]})


def prepare(root, output, workers):
    import av
    import PIL
    parts = source(root)
    require(av.__version__ == '16.1.0' and 1 <= workers <= 8)
    key = seal(output/'policy.json', dict(versions=[av.__version__,PIL.__version__,list(av.library_versions['libavcodec'])],
               inputs={p:PINS[p] for p in PARTS}, codec=OPTIONS, script=checksum(Path(__file__).read_bytes())))
    groups = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name, rows in parts.items():
            folder = output/name
            groups[name] = {}
            for i in range(0,len(rows),64):
                chunk = folder/f'{i:04}.json'
                batch = rows[i:i+64]
                if chunk.exists():
                    old = json.loads(chunk.read_bytes())
                    require(old['policy'] == key and [r['digest'] for r in old['rows']] == [r['digest'] for r in batch])
                    for r in old['rows']:
                        for label in ('plain','watch'):
                            checked(folder/(r['digest']+'.'+label+'.jpg'), r[label])
                    pin = checksum(chunk.read_bytes())
                else:
                    items = list(pool.map(lambda row:pair(folder,root/'样本库',row), batch))
                    pin = seal(chunk, dict(policy=key, rows=items))
                groups[name][chunk.name] = pin
                print(name,i+len(batch),'/',len(rows),flush=True)
    print(seal(output/'index.json', dict(policy=key, parts=groups)))


def inputs(folder, pin, name, records):
    """Return file references in manifest order. Callers verify the referenced bytes before use."""
    index = json.loads(checked(folder/'index.json',pin))
    policy = json.loads(checked(folder/'policy.json',index['policy']))
    require(name in PARTS and policy['inputs'] == {p:PINS[p] for p in PARTS}
            and policy['codec'] == OPTIONS and policy['versions'][0] == '16.1.0')
    encoded = []
    for file, digest in sorted(index['parts'][name].items()):
        require(Path(file).name == file)
        chunk = json.loads(checked(folder/name/file, digest))
        require(chunk['policy'] == index['policy'])
        encoded.extend(chunk['rows'])
    require([r['digest'] for r in encoded] == [r['digest'] for r in records])
    return encoded


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root', type=Path)
    ap.add_argument('output', type=Path)
    ap.add_argument('--workers', type=int, default=5)
    prepare(**vars(ap.parse_args()))
