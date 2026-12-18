"""Export the frozen six-frame network's dense response before peak selection. No replay labels."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
import os

import numpy as np
import torch

from scripts import fire_motion_replay as motion
from scripts.fire_onset import read, require, fingerprint

clips = motion.clips
DEV = motion.fit.PARTS
REPLAY = motion.PARTS
BLOCK = 96
SHAPE = (5, clips.H // 4, clips.W // 4)
DTYPE = np.dtype('<f4')


def inventory(root):
    """Identify the existing frame sets and verify exclusions including unscored histories."""
    manifest = {}
    used = [set() for _ in range(3)]
    replay = set()
    for part in (*DEV, *REPLAY):
        rows, _ = clips.read(root,part)
        values = motion.fit.identities(rows)
        motion.disjoint(used,values)
        if part in DEV:
            for keys, new in zip(used,values,strict=True):
                keys.update(new)
        else:
            require(not replay & values[1],'Repeated image between evaluation series')
            replay.update(values[1])
        manifest[part] = fingerprint((root/clips.HOME/part/'index.json').read_bytes())
    return manifest


def plan(root, device):
    home = root/clips.HOME
    chosen = read(home/'fit/selected.json',motion.SELECTED)
    return dict(chosen=motion.SELECTED, threshold=chosen['calibration']['cutoff'],
                code=fingerprint(Path(__file__).read_bytes()), source=inventory(root),
                torch=str(torch.__version__), device=device, block=BLOCK, shape=list(SHAPE), dtype=DTYPE.str)


def check(batch, metadata, raw):
    expected = [r['key'] for r in batch if r['state']=='ok']
    require(metadata['keys']==expected, 'Changed camera order')
    result = np.frombuffer(raw,dtype=DTYPE).reshape(-1,*SHAPE)
    require(len(result)==len(expected) and np.isfinite(result).all(),'Corrupt response map')
    return result


def reader(folder, source, rows):
    """Reconstruct deleted transient clips using only the recorded reference pixels."""
    lookup = {r['digest']:r for r in rows}

    @lru_cache(maxsize=18)
    def image(key):
        return clips.source.image(source,lookup[key])

    def load_frame(entry):
        cache = folder/'clips'/entry['key']
        if cache.is_file():
            return clips.load(folder,entry)
        keys = [*entry['refs'],entry['key']]
        images = [lookup[k] for k in keys]
        require(len(keys)==clips.N and clips.sequence(images,len(keys)-1)==list(range(clips.N)),
                'Invalid recovery sequence')
        result = clips.encode([image(k) for k in keys])
        require(result is not None and fingerprint(result.tobytes())==entry['sha'],
                'Rebuilt clip differs from recorded input')
        return result
    return load_frame


@torch.inference_mode()
def generate(net, device, load_frame, batch, pool):
    usable = [r for r in batch if r['state']=='ok']
    for start in range(0,len(usable),6):
        images = list(pool.map(load_frame,usable[start:start+6]))
        outputs = net(motion.fit.net.tensor(np.stack(images),device))
        yield outputs.cpu().numpy().astype(DTYPE,copy=False).tobytes()


def export(root, dest, parts, device):
    torch.set_num_threads(2)
    clips.init()
    config = plan(root,device)
    signature = clips.maps.seal(dest/'plan.json',config)
    net, cutoff = motion.fit.load(root,device)
    require(config['threshold']==cutoff,'Unexpected selection')
    with ThreadPoolExecutor(6) as pool:
        for part in parts:
            images, rows = clips.read(root,part)
            folder = root/clips.HOME/part
            load_frame = reader(folder,clips.dataset(root,part)[0],images)
            hashes = []
            for start in range(0,len(rows),BLOCK):
                batch = rows[start:start+BLOCK]
                path = dest/part/f'{start:05d}.json'
                binary = path.with_suffix('.bin')
                keys = [r['key'] for r in batch if r['state']=='ok']
                if not path.exists():
                    raw = b''.join(generate(net,device,load_frame,batch,pool))
                    check(batch,dict(keys=keys),raw)
                    sha = clips.maps.store(binary,raw)
                    clips.maps.seal(path,dict(keys=keys,data=sha,plan=signature,part=part,start=start))
                else:
                    record = read(path)
                    require((record['plan'],record['part'],record['start'])==(signature,part,start),
                            'Different map run')
                    check(batch,record,clips.maps.checked(binary,record['data']))
                hashes.append(fingerprint(path.read_bytes()))
                print(part,start+len(batch),len(rows),flush=True)
            index = clips.maps.seal(dest/part/'index.json',dict(plan=signature,hashes=hashes))
            print('sealed',part,index,flush=True)


def load(root, dest, part, signature, index):
    spec = read(dest/'plan.json', signature)
    require(spec['code']==fingerprint(Path(__file__).read_bytes()) and
            spec['source'][part]==fingerprint((root/clips.HOME/part/'index.json').read_bytes()),
            'Changed response extractor or source')
    info = read(dest/part/'index.json', index)
    rows,entries = clips.read(root,part)
    require(info['plan']==signature,'Mixed plans')
    source = {r['digest']:r for r in rows}
    for start,sha in zip(range(0,len(entries),BLOCK),info['hashes'],strict=True):
        path = dest/part/f'{start:05d}.json'
        batch = entries[start:start+BLOCK]
        metadata = read(path,sha)
        require((metadata['plan'],metadata['part'],metadata['start'])==(signature,part,start),'Wrong batch')
        raw = clips.maps.checked(path.with_suffix('.bin'),metadata['data'])
        values = iter(check(batch,metadata,raw))
        for entry in batch:
            row = source[entry['key']]
            yield row,entry,next(values) if entry['state']=='ok' else None


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('parts',nargs='+',choices=(*DEV,*REPLAY))
    parser.add_argument('--device',default='cpu',choices=('cpu','mps'))
    args = parser.parse_args()
    export(args.root.resolve(),args.dest,args.parts,args.device)
