"""Read all detector cells from the exact archived watch inputs. No labels or live IO."""
from io import BytesIO
from pathlib import Path
from time import monotonic
import argparse
import json

import numpy as np

from scripts.fire_feature_maps import checked,seal,store
from scripts.fire_ridge_proposals import (
    BLOCK, PRIMARY, SECONDARY, Output, checksum, datasets, observe, read, require,
)

LOCK = '752ef1ef4985362600247556a53a027b7f38764fff5a67dfb49e448002ee3a9c'
EDGES = (1280,1024)
STEPS = (8,16,32)
CELLS = tuple(sum((edge//d)**2 for d in STEPS) for edge in EDGES)


def grid(value,edge):
    expected = CELLS[EDGES.index(edge)]
    require(value.shape==(1,5,expected) and np.isfinite(value).all() and value.dtype==np.float32)
    require((value[0,2:]>=0).all() and (value[0,4]<=1).all())
    return value[0].T


def matrix(camera,raw,expected):
    from generic_agents.smoke_detector import _decode
    detectors = (camera.primary,camera.secondary)
    top = observe(camera,_decode(raw))
    require(np.array_equal(top,expected))
    return np.concatenate([grid(d.model.tensor,d.size) for d in detectors])


def batches(items):
    for offset in range(0,len(items),BLOCK):
        yield offset,items[offset:offset+BLOCK]


def load_piece(folder,entries,policy,rows,offset):
    file = folder/f'{offset:04}.json'
    card = json.loads(checked(file,entries[file.name]))
    require(card['policy']==policy and card['images']==[r['watch'] for r in rows])
    raw = checked(file.with_suffix('.npy'),card['data'])
    values = np.load(BytesIO(raw),allow_pickle=False)
    require(values.shape==(len(rows),sum(CELLS),5) and values.dtype==np.float32 and np.isfinite(values).all())
    return values


def capture(root,enc,bank,out):
    import cv2
    from generic_agents.fire_compute import load_detector
    cv2.setNumThreads(1)
    camera = load_detector('coreml')
    require([camera.primary.digest,camera.secondary.digest]==[PRIMARY,SECONDARY])
    require((camera.primary.size,camera.secondary.size)==EDGES)
    for detector in (camera.primary,camera.secondary):
        detector.model = Output(detector.model)
    start = monotonic()
    index = json.loads(checked(bank/'index.json',LOCK))
    sets = datasets(root,enc)
    policy = seal(out/'settings.json',dict(source=LOCK,edges=EDGES,steps=STEPS,
                  opencv=cv2.__version__,script=checksum(Path(__file__).read_bytes())))
    pins = {}
    for name in ('train','valid','timeline','days'):
        folder,items = sets[name]
        existing = read(bank,name,items,index[name])
        files = {}
        for offset,batch in batches(items):
            path = out/name/f'{offset:04}.json'
            if not path.exists():
                data = []
                for i,r in enumerate(batch,offset):
                    jpeg = checked(folder/(r['digest']+'.watch.jpg'),r['watch'])
                    data.append(matrix(camera,jpeg,existing[i]))
                buf = BytesIO()
                np.save(buf,np.stack(data),allow_pickle=False)
                pin = store(path.with_suffix('.npy'),buf.getvalue())
                seal(path,dict(images=[r['watch'] for r in batch],data=pin,policy=policy))
            files[path.name] = checksum(path.read_bytes())
            load_piece(out/name,files,policy,batch,offset)
            if offset%(BLOCK*8)==0:
                print(name,offset+len(batch),len(items),round(monotonic()-start,1),flush=True)
        pins[name] = seal(out/name/'index.json',dict(files=files,policy=policy))
        print(name,pins[name],flush=True)
    print('index',seal(out/'index.json',pins))


def restore(folder,key,items,pin):
    reference = json.loads(checked(folder/key/'index.json',pin))
    config = json.loads(checked(folder/'settings.json',reference['policy']))
    require(config['script']==checksum(Path(__file__).read_bytes()) and config['source']==LOCK)
    require(list(reference['files'])==[f'{offset:04}.json' for offset,_ in batches(items)])
    for offset,batch in batches(items):
        yield from load_piece(folder/key,reference['files'],reference['policy'],batch,offset)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('root','encoded','prior','out'):
        parser.add_argument(arg,type=Path)
    args = parser.parse_args()
    capture(args.root,args.encoded,args.prior,args.out)
