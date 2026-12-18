"""No labels, source URLs or prior predictions are consulted when making the four-model ledger."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import json
import os

import cv2
from generic_agents.fire_compute import load_detector
from scripts import fire_sensitive as detector, fire_bench as bench
from scripts.fire_feature_maps import checked,digest,seal
from scripts.fire_plume_inputs import partition

RAW = '火情原始标注'
FRAMES = '9dc9c78d806e9d0e961a74f321e27cfceeb75bc6923a4a8f1f6f60a110063426'
METHODS = ('primary','secondary','tiger','sensitive')
PINS = (bench.PRIMARY,bench.SECONDARY,bench.CANDIDATE,detector.MODEL)


def init(root):
    global models
    cv2.setNumThreads(1)
    pair = load_detector('cpu')
    if (pair.primary.digest,pair.secondary.digest)!=PINS[:2]:
        raise ValueError('Different live model')
    models = (pair.primary,pair.secondary,bench.Candidate(root/'盲测/pyronear11.onnx'),
              detector.Sensitive(root/detector.HOME/'sensitive-cpu.tar.gz'))


def process(job):
    folder, row = job
    image = detector.image(folder,row)
    key = row['digest']
    found = {}
    for mode,model in zip(METHODS,models,strict=True):
        score,box = model(image)
        found[mode] = dict(key=key,score=score,box=box)
        detector.check([row],[found[mode]])
    return dict(key=key,outputs=found)


def run(root):
    src,dest = root/RAW,root/detector.HOME
    frames = json.loads(checked(src/'inputs.json',FRAMES))
    partition(frames)
    if len(frames)!=121:
        raise ValueError('Missing exposures')
    sources = [digest(Path(path).read_bytes()) for path in (__file__,bench.__file__,
                        detector.__file__,detector.runtime.__file__)]
    pin = seal(dest/'foreign-plan.json',dict(models=dict(zip(METHODS,PINS,strict=True)),
            inputs=FRAMES,threshold=.5,policy='independent full frame, maximum score',code=sources))
    path = dest/'foreign.json'
    if path.exists():
        old = json.loads(path.read_bytes())
        if (old['plan']!=pin or old['check']!=digest(detector.encode(old['rows'])) or
                [r['key'] for r in old['rows']]!=[r['digest'] for r in frames]):
            raise ValueError('Corrupt replay')
        for frame in frames:
            detector.image(src,frame)
        return digest(path.read_bytes())
    with ProcessPoolExecutor(4,initializer=init,initargs=(root,)) as pool:
        rows = list(pool.map(process,[(src,r) for r in frames]))
    return detector.save(path,pin,rows)


if __name__=='__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    print(run(p.parse_args().root.resolve()))
