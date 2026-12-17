"""Unconfirmed _fp sequences are stress inputs, not verified negatives."""
import argparse
from pathlib import Path
import json
import os
from PIL import Image
from scripts.fire_pair_background import checked
from scripts.fire_pair_data import freeze,sha

GUPO = '78c8620c867a86fa45c3b91b7299c0a8ae73af71c1a360c237db9f5fef642a91'


def inputs(root):
    data = json.loads(checked(root/'gupo.json',GUPO))
    items=[]
    for seq in data:
        for i,r in enumerate([seq]+seq['history']):
            path=(root/r['file']).resolve()
            if not path.is_relative_to(root.resolve()) or sha(path.read_bytes())!=r['sha256']:
                raise ValueError('Unverified stress input')
            with Image.open(path) as picture:
                size=list(picture.size)
            items.append(dict(digest=r['sha256'],file=r['file'],target=i==0,stamp=r['timestamp'],
                            site=seq['site'],group=seq['group'],size=size))
    if len(items)!=len({r['digest'] for r in items}):
        raise ValueError('Repeated stress input')
    return sorted(items,key=lambda x:(x['group'],x['stamp']))


def run(root,output,device):
    from scripts.fire_fine_predict import seal, calibrated, infer, fingerprint
    import torch
    import cv2
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    version,path=seal(output,device)
    freeze(output/'predict.json',version)
    limit=calibrated(output)
    rows=inputs(root)
    freeze(output/'stress.inputs.json',rows)
    forecasts=infer(root,rows,path,device,output/'cache'/'stress')
    freeze(output/'stress.json',dict(configuration=fingerprint(version),outputs=forecasts,
        weights=version['model'],inputs=sha((output/'stress.inputs.json').read_bytes()),
        checksum=fingerprint(forecasts),limit=limit))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--device',choices=['cpu','mps','cuda'],default='cpu')
    run(**vars(p.parse_args()))
