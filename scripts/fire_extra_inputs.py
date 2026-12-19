"""H.264 paired views and label-free timeline for a forward-only smoke test."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

from PIL import Image

from scripts.fire_bench import _read
from scripts.fire_codec_baseline import ARCHIVE as STILLS
from scripts.fire_extra_source import jobs
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_fresh_source import require
from scripts.fire_gateway_keyframes import keyframe, OPTIONS
from scripts.fire_sensor_size import render, PROFILES
from scripts.fire_unseen_seal import previous

PLAN = "9608be94b33112f86da12bab8f488afafac347758589868e0bb3a2f6eeed5267"
DAYS = "265a5d077dd6962d43029aba36b0b1c70331cc40036e50e8f173e8e5f77f9ee7"


def read(path, pin):
    return json.loads(checked(path, pin))


def days(root):
    base = root/'连续视频/网关逐帧复核/stills'
    paths = read(base/'plan.json', read(base/'sealed.json', STILLS)['plan'])['images']
    paths = {sha: name for name, sha in paths if name.startswith('连续值守对照/')}
    directory = root/'远景烟羽解码训练-1218/days'
    controls = []
    for name, pin in sorted(read(directory/'index.json', DAYS).items()):
        require(Path(name).name == name, 'Unsafe ledger')
        block = read(directory/name, pin)
        require(block['archive'] == STILLS and block['options'] == OPTIONS, 'Wrong daily control')
        for row in block['rows']:
            require(int(Path(paths[row['digest']]).stem) == row['stamp'], 'Bad control clock')
            controls.append(dict(stamp=row['stamp'], key=row['digest'], file=paths[row['digest']],
                                 sha=row['digest'], packet=row['packet'], watch=row['watch'], stream='history'))
    require(len(controls) == len(paths) == 2880, 'Control set changed')
    require(all(0 < b['stamp']-a['stamp'] <= 90 for a, b in zip(controls, controls[1:])), 'Control gap')
    return controls


def material(out):
    plan = read(out/'plan.json', PLAN)
    received = json.loads((out/'received.json').read_bytes())
    keys = {key: item['digest'] for (_, _, _, key), item in zip(jobs(plan), received, strict=True)
            if key == item['key']}
    require(len(keys) == 952, 'Unmatched photo')
    rows = []
    for view in plan['selected']:
        stream = digest(view['group'].encode())
        for f in view['frames']:
            key = digest((view['group']+'/'+f['href']).encode())
            rows.append(dict(key=key, sha=keys[key], file='frames/'+key+'.jpg',
                             stream=stream, stamp=f['stamp']))
    return rows


def audit(root, out, rows):
    hashes, tested, trained = previous(root)
    for rec in json.loads((root/'独立首烟/inputs.json').read_bytes()):
        hashes.add(rec['digest'])
        tested.add(rec['group'].split('_')[-1])
    plan = read(out/'plan.json', PLAN)
    views = [item['camera'] for item in plan['selected']]
    require(not hashes.intersection(row['sha'] for row in rows), 'Shared original photo')
    require(len({r['sha'] for r in rows}) == len(rows), 'Repeated camera bytes')
    require(len({(r['stream'], r['stamp']) for r in rows}) == len(rows), 'Repeated exposure')
    print('historical files', len(hashes), 'previous views', len(set(tested)), 'new directions',
          sorted(set(views)-tested), 'new sites', sorted({x.split('-')[0] for x in views}
          - {x.split('-')[0] for x in tested}), flush=True)
    return seal(out/'split.json', dict(plan=PLAN, received=digest((out/'received.json').read_bytes()),
                                      prior=digest(''.join(sorted(hashes)).encode()),
                                      seen=sorted(tested), trained=sorted(trained)))


def convert(base, folder, rec):
    from generic_agents.instance_live_video_runner import picture
    raw = _read(base, dict(file=rec['file'], sha256=rec['sha']))
    target = folder/rec['key']
    manifest = target/'image.json'
    if not manifest.exists():
        with Image.open(BytesIO(raw)) as source:
            decoded, packet = keyframe(source.convert('RGB'))
        rgb = decoded.to_image()
        actual = picture(decoded)
        items = {}
        for name in ('normal', 'primary'):
            size, data = render(rgb, PROFILES[name])
            if name == 'normal':
                require(actual == data, 'Production frame differs')
            require(0 < len(data) <= 1048576, 'Gateway limit exceeded')
            items[name] = dict(size=size, sha=store(target/(name+'.jpg'), data))
        seal(manifest, dict(key=rec['key'], sha=rec['sha'], packet=packet, images=items))
    raw_meta = manifest.read_bytes()
    meta = json.loads(raw_meta)
    require(meta['sha'] == rec['sha'] and meta['key'] == rec['key'], 'Wrong frame')
    for name in ('normal', 'primary'):
        checked(target/(name+'.jpg'), meta['images'][name]['sha'])
    if 'watch' in rec:
        require(rec['watch'] == meta['images']['normal']['sha'] and rec['packet'] == meta['packet'],
                'Historical control changed')
    return dict(stamp=rec['stamp'], stream=rec['stream'], key=rec['key'], pin=digest(raw_meta))


def prepare(root, out, part):
    import av
    import PIL
    control = part == 'days'
    rows = days(root) if control else material(out)
    parent = root if control else out
    split = DAYS if control else audit(root, out, rows)
    folder = out/'encoded'/part
    method = seal(folder/'method.json', dict(split=split, options=OPTIONS, pillow=PIL.__version__,
                  av=av.__version__, codec=av.library_versions['libavcodec'],
                  profiles=PROFILES, script=digest(Path(__file__).read_bytes())))
    with ThreadPoolExecutor(5) as pool:
        items = []
        for row in pool.map(lambda x: convert(parent, folder, x), rows):
            items.append(row)
            if not len(items) % 200:
                print(part, len(items), flush=True)
    print(part, seal(folder/'index.json', dict(method=method, items=items)), flush=True)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('out', type=Path)
    cli.add_argument('part', choices=('days', 'new'))
    args = cli.parse_args()
    prepare(args.root, args.out, args.part)
