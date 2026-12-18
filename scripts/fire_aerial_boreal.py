"""Isolated aerial replay on the full Boreal Forest Fire subset C test partition."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import os
from pathlib import Path
import re

import cv2
import numpy as np

from generic_agents.smoke_detector import SmokeDetector, _decode
from scripts import fire_bench as bench, fire_canopy as canopy
from scripts.fire_feature_maps import checked,seal
from scripts.fire_onset import fingerprint, read, require, serialize
from scripts.fire_onset_rank import iou

SOURCE = '芬兰无人机原片'
HOME = '无人机烟羽定位'
CATALOG = 'ba2051b4d71b6fc70fc7cc5f79d41b68aef4d777b6fe632c501fd7cc67d48057'
PREFIX = '/Boreal-Forest-Fire/Boreal-Forest-Fire-Subset-C/'
NAMES = ('primary','secondary','raccoon','quokka')
SITES = {'evo':15,'heinola':7,'karkkila':12,'ruokolahti':6}
CUTOFF = .5


def catalog(root):
    rows = read(root/SOURCE/'metax-files-00000.json')['results']
    entries = [r for r in rows if r['pathname'].startswith(PREFIX) and '/test/' in r['pathname']]
    lookup = {r['pathname'][len(PREFIX):]:[r['size'],r['checksum']] for r in entries}
    require(len(entries)==len(lookup)==160 and fingerprint(serialize(lookup))==CATALOG,
            'Official test partition changed')
    return lookup


def original(root,inventory,stem,channel):
    require(channel in ('images','sam_masks','manual_masks'),'Unsupported test input')
    name = stem+('.jpg' if channel=='images' else '.png')
    key = channel+'/test/'+name
    require(key in inventory and Path(name).name==name,'Unknown boreal sample')
    size,digest = inventory[key]
    base = root/SOURCE/'subset-C/test'/channel
    path = (base/name).resolve()
    require(path.is_relative_to(root/SOURCE) and digest.startswith('sha256:'),'Unverified aerial path')
    raw = checked(path,digest[7:])
    require(len(raw)==size,'Truncated sample')
    return raw


def site(stem):
    result = stem.lower().split('dji',1)[0].rstrip('_')
    require(result in SITES,'Unrecognized aerial site')
    return result


def images(root):
    """Build an image-only manifest without opening any ground truth."""
    inv = catalog(root)
    records = []
    for key in sorted(inv):
        if not key.startswith('images/test/'):
            continue
        stem = Path(key).stem
        raw = original(root,inv,stem,'images')
        records.append(dict(key=fingerprint(raw),name=stem,location=site(stem)))
    require(len({r['key'] for r in records})==40 and
            all(sum(r['location']==s for r in records)==n for s,n in SITES.items()),'Missing test views')
    return records


def agreement(detections):
    # Each model has at most one vote. Use a real detector box as the representative.
    candidates = []
    for name in NAMES:
        p,box = detections[name]
        if p>=CUTOFF:
            require(box is not None,'Missing confident location')
            candidates.append((p,box))
    groups = []
    for p,box in candidates:
        mates = [iou(box,b) for _,b in candidates if iou(box,b)>=.3]
        if len(mates)>=2:
            groups.append((len(mates),sum(mates),p,box))
    return max(groups)[-1] if groups else None


def validate(detections):
    require(set(detections)==set(NAMES),'Different aerial detectors')
    for p,box in detections.values():
        require(0<=p<=1 and (box is not None or p<CUTOFF),'Invalid detection')
        if box is not None:
            a,b,c,d = box
            require(0<=a<c<=1 and 0<=b<d<=1,'Invalid image coordinates')


@lru_cache(maxsize=1)
def models(root):
    baseline = SmokeDetector(os.environ['GA_SMOKE_PRIMARY_ONNX'],os.environ['GA_SMOKE_SECONDARY_ONNX'],
                             primary_sha256=bench.PRIMARY,secondary_sha256=bench.SECONDARY)
    others = {k:canopy.load(root/canopy.HOME/'权重',k) for k in ('raccoon','quokka')}
    return baseline,others


def observe(raw,detectors):
    img = _decode(raw)
    baseline,others = detectors
    output = dict(primary=baseline.primary(img),secondary=baseline.secondary(img))
    for name,session in others.items():
        boxes = canopy.detect(session,img)
        output[name] = boxes[0] if boxes else [0.,None]
    validate(output)
    return dict(size=list(img.shape[1::-1]),detectors=output,consensus=agreement(output))


def plan(records):
    return dict(inputs=records,partition=CATALOG,threshold=CUTOFF,models=[bench.PRIMARY,bench.SECONDARY,
                *[canopy.MODELS[n][2] for n in NAMES[2:]]],cv=cv2.__version__,numpy=np.__version__,
                onnx=canopy.ort.__version__,code=[fingerprint(Path(p).read_bytes()) for p in
                (__file__,canopy.__file__,bench.SmokeDetector.__init__.__code__.co_filename)])


def run(root):
    require(os.environ.get('GA_SMOKE_PROVIDER','cpu')=='cpu','CPU inference required')
    cv2.setNumThreads(1)
    folder = root/HOME
    records = images(root)
    pin = seal(folder/'plan.json',plan(records))
    models_loaded = models(root)
    inventory = catalog(root)

    def predict(item):
        path = folder/'outputs'/(item['key']+'.json')
        if path.exists():
            row = read(path)
            require(row['plan']==pin and row['key']==item['key'],'Unrelated inference')
            validate(row['detectors'])
            require(row['consensus']==agreement(row['detectors']),'Inconsistent votes')
        else:
            raw = original(root,inventory,item['name'],'images')
            result = observe(raw,models_loaded)
            row = dict(plan=pin,key=item['key'],**result)
        return seal(path,row)

    with ThreadPoolExecutor(max_workers=5) as pool:
        hashes = list(pool.map(predict,records))
    print(seal(folder/'predictions.json',dict(plan=pin,outputs=hashes)))


def verified(root,pin):
    require(isinstance(pin,str) and re.fullmatch('[0-9a-f]{64}',pin),'Explicit prediction seal required')
    folder = root/HOME
    record = read(folder/'predictions.json',pin)
    records = images(root)
    require(read(folder/'plan.json',record['plan'])==plan(records),'Changed protocol')
    for entry,sha in zip(records,record['outputs'],strict=True):
        row = read(folder/'outputs'/(entry['key']+'.json'),sha)
        validate(row['detectors'])
        require(row['key']==entry['key'] and row['plan']==record['plan'] and
                row['consensus']==agreement(row['detectors']),'Wrong aerial exposure')
        yield entry,row


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    run(parser.parse_args().root.resolve())
