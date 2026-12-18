"""Sensitivity check for the published 1024 RGB conversion and the 0.20 score line."""
import argparse
import io
import os
from pathlib import Path

import numpy as np
import PIL
from PIL import Image

from scripts import fire_aerial_boreal as aerial
from scripts.fire_aerial_review import FROZEN,decode_mask,measure
from scripts.fire_onset import read, require, fingerprint


def scores(raw,detectors):
    with Image.open(io.BytesIO(raw),formats=('JPEG',)) as source:
        require(source.mode=='RGB','Unexpected aerial color space')
        x = np.array(source.resize((1024,1024))).transpose(2,0,1)[None].astype(np.float32)/255.
    result = {}
    for key,session in detectors.items():
        response = session.run(None,{'images':x})[0]
        boxes = aerial.canopy.choose(response)
        result[key] = boxes[0] if boxes else [0.,None]
    return result


def convert(root):
    data = list(aerial.verified(root,FROZEN))
    inv = aerial.catalog(root)
    engines = {k:aerial.canopy.load(root/aerial.canopy.HOME/'权重',k) for k in ('raccoon','quokka')}
    output = {}
    for item,_ in data:
        raw = aerial.original(root,inv,item['name'],'images')
        output[item['key']] = scores(raw,engines)
    return aerial.seal(root/aerial.HOME/'input-check.json',dict(previous=FROZEN,pillow=PIL.__version__,
                       code=fingerprint(Path(__file__).read_bytes()),predictions=output))


def compare(root,sha):
    require(sha and len(sha)==64,'Missing sealed image predictions')
    new = read(root/aerial.HOME/'input-check.json',sha)
    require(new['previous']==FROZEN and new['code']==fingerprint(Path(__file__).read_bytes()),
            'Different comparison')
    data = list(aerial.verified(root,FROZEN))
    require(set(new['predictions'])=={r['key'] for r,_ in data},'Different samples')
    table = {}
    inv = aerial.catalog(root)
    for item,baseline in data:
        mask = decode_mask(aerial.original(root,inv,item['name'],'sam_masks'),baseline['size'])
        for name in ('raccoon','quokka'):
            for method,prediction in [('linear',baseline['detectors']),('pillow',new['predictions'][item['key']])]:
                value,box = prediction[name]
                require(0<=value<=1 and (value<.2 or box is not None),'Missing aerial location')
                for cutoff in (.2,.5):
                    result = measure(mask,box if value>=cutoff else None)
                    cells = table.setdefault(f'{name}_{method}_{cutoff}',dict(fired=0,center=0,hit=0))
                    cells['fired'] += int(result['fired'])
                    cells['center'] += int(result['center'])
                    cells['hit'] += int(result['overlap']>=.5)
    print(table)
    return aerial.seal(root/aerial.HOME/'input-report.json',dict(inputs=sha,summary=table))


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--compare',metavar='SHA256')
    args = parser.parse_args()
    root = args.root.resolve()
    print(convert(root) if args.compare is None else compare(root,args.compare))
