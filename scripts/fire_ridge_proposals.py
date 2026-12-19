"""Offline camera replay. Preserve weak candidates before filtering or attaching labels."""
import argparse
from io import BytesIO
import json
from pathlib import Path
import time

import numpy as np

from scripts.fire_bench import checksum, PRIMARY, SECONDARY
from scripts.fire_codec_baseline import load
from scripts.fire_codec_pairs import inputs, source
from scripts.fire_feature_maps import seal, checked, store
from scripts.fire_prior_cues import require

INDEX = 'e0b66868a029cbbb6f95e17323f84daa45a7c14cd67bd07b64532acb857630e8'
DAYS = '265a5d077dd6962d43029aba36b0b1c70331cc40036e50e8f173e8e5f77f9ee7'
BASE = '68172cccf58592eb1f8d0207010a49648a57e1e0e92f060789c2be9783842c0e'
BLOCK = 48
COUNT = 512


def datasets(root, encoded):
    parts = source(root)
    sets = {}
    for name in ('train','valid'):
        items = inputs(encoded/'data', INDEX, name, parts[name])
        for row, original in zip(items, parts[name], strict=True):
            row.update({k:original[k] for k in ('group','stamp')})
        sets[name] = encoded/'data'/name,items
    sets.update(load(root, encoded, INDEX, DAYS))
    for key in ('watch','digest'):
        keys = [frame[key] for _,rows in sets.values() for frame in rows]
        require(len(set(keys)) == len(keys) == 7031)
    return sets


class Output:
    """Local tap. Do not patch the model or implement another resize path."""
    def __init__(self, session):
        self.session = session

    def run(self, *args):
        returned = self.session.run(*args)
        self.tensor = returned[0]
        return returned


def proposals(raw, shape, size):
    if (raw.shape[0:2] != (1,5) or raw.ndim != 3 or raw.shape[-1] < COUNT or
            not np.isfinite(raw).all() or raw[0,4].min()<0 or raw[0,4].max()>1):
        raise ValueError('Invalid detector outputs')
    h,w = shape[:2]
    scale = size / max(h,w)
    rw,rh = round(w*scale),round(h*scale)
    rank = np.argsort(-raw[0,4], kind='stable')[:COUNT]
    x,y,bw,bh,score = raw[0,:,rank].astype(np.float64).T
    x -= (size-rw)//2
    y -= (size-rh)//2
    boxes = np.stack(((x-bw/2)/rw, (y-bh/2)/rh, (x+bw/2)/rw, (y+bh/2)/rh), axis=1)
    return np.column_stack((boxes.clip(0,1), score)).astype(np.float32)


def observe(camera, image):
    found = []
    for detector in (camera.primary, camera.secondary):
        score, box = detector(image)
        choices = proposals(detector.model.tensor, image.shape, detector.size)
        require(choices[0,4]==score and (not box or np.allclose(box,choices[0,:4],atol=1e-6)))
        found.append(choices)
    return np.stack(found)


def extract(root, encoded, out, provider):
    import cv2
    from generic_agents.fire_compute import load_detector
    from generic_agents.smoke_detector import _decode

    sets = datasets(root,encoded)
    camera = load_detector(provider)
    require([camera.primary.digest, camera.secondary.digest] == [PRIMARY,SECONDARY])
    for detector in (camera.primary, camera.secondary):
        detector.model = Output(detector.model)
    config = dict(index=INDEX,days=DAYS,weights=[PRIMARY,SECONDARY], provider=provider,
                  count=COUNT,block=BLOCK,opencv=cv2.__version__,script=checksum(Path(__file__).read_bytes()))
    policy = seal(out/'policy.json',config)
    begin = time.monotonic()
    blocks = {}
    for name, (folder, rows) in sets.items():
        group = {}
        for offset in range(0,len(rows),BLOCK):
            batch = rows[offset:offset+BLOCK]
            target = out/name/f'{offset:04}.npy'
            card = target.with_suffix('.json')
            inputs = [r['watch'] for r in batch]
            if card.is_file():
                prior = json.loads(card.read_bytes())
                require(prior['inputs']==inputs and prior['policy']==policy)
                checked(target,prior['sha'])
            else:
                raw = [checked(folder/(r['digest']+'.watch.jpg'),r['watch']) for r in batch]
                blob = BytesIO()
                np.save(blob, np.stack([observe(camera,_decode(b)) for b in raw]), allow_pickle=False)
                pin = store(target,blob.getvalue())
                seal(card,dict(inputs=inputs,policy=policy,sha=pin))
            group[card.name] = checksum(card.read_bytes())
            if offset % (BLOCK*5)==0 or offset+BLOCK>=len(rows):
                print(name,offset+len(batch),len(rows),round(time.monotonic()-begin,1),flush=True)
        blocks[name] = seal(out/name/'index.json',dict(policy=policy,blocks=group))
    print(seal(out/'index.json',blocks),flush=True)


def read(out, name, rows, pin):
    meta = json.loads(checked(out/name/'index.json',pin))
    policy = json.loads(checked(out/'policy.json',meta['policy']))
    require(policy['weights']==[PRIMARY,SECONDARY] and policy['index']==INDEX and policy['days']==DAYS)
    require(policy['script']==checksum(Path(__file__).read_bytes()))
    chunks = []
    for offset in range(0,len(rows),BLOCK):
        file = out/name/f'{offset:04}.json'
        card = json.loads(checked(file,meta['blocks'][file.name]))
        batch = rows[offset:offset+BLOCK]
        require(card['inputs']==[r['watch'] for r in batch] and card['policy']==meta['policy'])
        raw = checked(file.with_suffix('.npy'),card['sha'])
        part = np.load(BytesIO(raw),allow_pickle=False)
        require(part.shape==(len(batch),2,COUNT,5) and np.isfinite(part).all())
        chunks.append(part)
    return np.concatenate(chunks)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ('root','encoded','out'):
        ap.add_argument(arg,type=Path)
    ap.add_argument('--provider',choices=('coreml','cpu'),required=True)
    extract(**vars(ap.parse_args()))
