"""Lossless diagnostic tap just before watch downsampling. Offline archives only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

from scripts.fire_bench import _read, checksum
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_prior_cues import require

SPLITS = ('valid','timeline','days')
CHUNK = 24


def archive(root,encoded,*,training=False):
    from scripts.fire_ridge_proposals import datasets,source
    from scripts.fire_codec_baseline import ARCHIVE
    captures = root/'连续视频/网关逐帧复核/stills'
    plan = json.loads(checked(captures/'sealed.json',ARCHIVE))
    paths = {key:name for name,key in json.loads(checked(captures/'plan.json',plan['plan']))['images']
             if name.startswith('连续值守对照/')}
    for rows in source(root).values():
        for item in rows:
            paths[item['digest']] = '样本库/'+item['file']
    groups = datasets(root,encoded)
    return {name:[dict(file=paths[row['digest']],**{k:row[k] for k in ('digest','watch','packet','plain')})
                  for row in groups[name][1]] for name in (('train',) if training else SPLITS)}


def decode(root,dest,row):
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    from scripts.fire_gateway_keyframes import keyframe

    raw = _read(root,dict(file=row['file'],sha256=row['digest']))
    with Image.open(BytesIO(raw)) as opened:
        require(0<opened.width*opened.height<=16_000_000 and not getattr(opened,'is_animated',False))
        frame,packet = keyframe(opened.convert('RGB'))
    require(packet==row['packet'] and checksum(picture(frame))==row['watch'])
    full = frame.to_image()
    require(full.mode=='RGB' and full.size==(frame.width,frame.height))
    pin = store(dest/(packet+'.rgb'),full.tobytes())
    return dict(packet=packet,rgb=pin,size=list(full.size))


def blocks(items):
    for start in range(0,len(items),CHUNK):
        yield f'{start:04}.json',items[start:start+CHUNK]


def build(root,dest,manifest,workers,*,training=False):
    import av
    require(av.__version__=='16.1.0' and 1<=workers<=8)
    start = monotonic()
    rows = json.loads(checked(dest/'input.json',manifest))
    splits = ('train',) if training else SPLITS
    require(set(rows)==set(splits))
    with ThreadPoolExecutor(workers) as pool:
        for name in splits:
            index = {}
            for num,(file,part) in enumerate(blocks(rows[name])):
                card = dest/name/file
                if card.exists():
                    data = json.loads(card.read_bytes())
                    require(data['input']==manifest and [v['packet'] for v in data['items']]==[r['packet'] for r in part])
                    for x in data['items']:
                        checked(dest/(x['packet']+'.rgb'),x['rgb'])
                else:
                    pending = [pool.submit(decode,root,dest,row) for row in part]
                    seal(card,dict(input=manifest,items=[p.result() for p in pending]))
                index[file] = checksum(card.read_bytes())
                if num%10==0:
                    print(name,file,round(monotonic()-start,1),flush=True)
            print(name,seal(dest/name/'index.json',index),flush=True)


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for k in ('root','encoded','dest'):
        p.add_argument(k,type=Path)
    p.add_argument('--input')
    p.add_argument('--training-only',action='store_true')
    p.add_argument('--workers',default=4,type=int)
    a = p.parse_args()
    if a.input:
        build(a.root.resolve(),a.dest,a.input,a.workers,training=a.training_only)
    else:
        print(seal(a.dest/'input.json',archive(a.root.resolve(),a.encoded,training=a.training_only)))
