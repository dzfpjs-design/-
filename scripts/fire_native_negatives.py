"""Same 720p decoded images before/after final JPEG. Preselected hard cases, not camera-days."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

from scripts.fire_bench import _read, PRIMARY, SECONDARY, checksum
from scripts.fire_feature_maps import checked,seal,store
from scripts.fire_prior_cues import require

PINS = {'外部烟羽':'7ba73eb771d504827510471b96c94405f44f7221e110e30f8f32c3c87dc427ce',
        '外部干扰':'1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'}


def records(root):
    items = {}
    for group,pin in PINS.items():
        cases = json.loads(checked(root/group/'manifest.json',pin))
        positive = group=='外部烟羽'
        require(len(cases)==(64 if positive else 681))
        for row in cases:
            require(positive or row['label_basis']=='publisher_confirmed_no_smoke_v2_false_positive')
            items[row['sha256']] = (group,row)
    require(len(items)==745)
    return items


def materialize(root,dest):
    import av
    from PIL import Image
    from scripts.fire_gateway_keyframes import keyframe
    from generic_agents.instance_live_video_runner import picture
    require(av.__version__=='16.1.0')

    def one(item):
        group,row = item
        with Image.open(BytesIO(_read(root/group,row))) as source:
            require(source.size==(1280,720))
            decoded,packet = keyframe(source.convert('RGB'))
        key = row['sha256']
        return dict(digest=key,packet=packet,
                    rgb=store(dest/(key+'.rgb'),decoded.to_image().tobytes()),
                    watch=store(dest/(key+'.jpg'),picture(decoded)))
    cases = records(root)
    with ThreadPoolExecutor(4) as pool:
        return seal(dest/'index.json',list(pool.map(one,[cases[k] for k in sorted(cases)])))


def run(dest,pin):
    import cv2
    import numpy as np
    from generic_agents.fire_compute import load_detector
    from generic_agents.smoke_detector import _decode
    from scripts.fire_ridge_proposals import Output,observe
    cv2.setNumThreads(1)
    camera = load_detector('coreml')
    require([camera.primary.digest,camera.secondary.digest]==[PRIMARY,SECONDARY])
    for d in (camera.primary,camera.secondary):
        d.model = Output(d.model)
    items = json.loads(checked(dest/'index.json',pin))
    require(len(items)==len(set(x['digest'] for x in items))==745)
    files = {}
    for i in range(0,len(items),32):
        path = dest/f'{i:04}.json'
        if not path.exists():
            batch = []
            for row in items[i:i+32]:
                key = row['digest']
                raw = np.frombuffer(checked(dest/(key+'.rgb'),row['rgb']),np.uint8).reshape(720,1280,3)
                jpg = _decode(checked(dest/(key+'.jpg'),row['watch']))
                require(jpg.shape==raw.shape)
                batch.append(np.stack([observe(camera,cv2.cvtColor(raw,cv2.COLOR_RGB2BGR)),observe(camera,jpg)]))
            buf = BytesIO()
            np.save(buf,np.stack(batch),allow_pickle=False)
            seal(path,dict(inputs=pin,weights=[PRIMARY,SECONDARY],data=store(path.with_suffix('.npy'),buf.getvalue())))
        card = json.loads(path.read_bytes())
        require(card['inputs']==pin and card['weights']==[PRIMARY,SECONDARY])
        checked(path.with_suffix('.npy'),card['data'])
        files[path.name] = checksum(path.read_bytes())
        if i%160==0:
            print(i,flush=True)
    return seal(dest/'replay.json',dict(inputs=pin,files=files))


def report(root,dest,pin):
    import numpy as np
    from scripts.fire_native_coverage import select,covered
    cases = records(root)
    summary = json.loads(checked(dest/'replay.json',pin))
    inputs = json.loads(checked(dest/'index.json',summary['inputs']))
    require([x['digest'] for x in inputs]==sorted(cases))
    predictions = {}
    for start in range(0,len(inputs),32):
        name = f'{start:04}.json'
        card = json.loads(checked(dest/name,summary['files'][name]))
        require(card['inputs']==summary['inputs'] and card['weights']==[PRIMARY,SECONDARY])
        data = np.load(BytesIO(checked(dest/(name[:-5]+'.npy'),card['data'])),allow_pickle=False)
        for pair,item in zip(data,inputs[start:start+32],strict=True):
            predictions[item['digest']] = {k:select(b[None]) for k,b in zip(('native','watch'),pair,strict=True)}
    result = {'choices':seal(dest/'choices.json',predictions),'replay':pin}
    for mode in ('native','watch'):
        scores = {}
        for rule in ('paired','strong','agreement'):
            matched,marked,negative = [],[],[]
            for key,v in predictions.items():
                group,t = cases[key]
                pair = v[mode]
                box = (pair.get('strong') if covered(pair['strong'],pair['paired']) else None
                       ) if rule=='agreement' and pair['paired'] else pair.get(rule)
                if not box:
                    continue
                if group=='外部干扰':
                    negative.append(key)
                else:
                    marked.append(key)
                    if any(covered(box,q) for q in t['boxes']):
                        matched.append(key)
            scores[rule] = dict(matched=matched,marked=marked,negative=negative)
            print(mode,rule,len(matched),len(marked),len(negative))
        result[mode] = scores
    return seal(dest/'report.json',result)


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('dest',type=Path)
    group = p.add_mutually_exclusive_group()
    group.add_argument('--inputs')
    group.add_argument('--predictions')
    args = p.parse_args()
    if args.inputs:
        print(run(args.dest,args.inputs))
    elif args.predictions:
        print(report(args.root,args.dest,args.predictions))
    else:
        print(materialize(args.root.resolve(),args.dest))
