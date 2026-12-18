"""Read reference masks only after the full 40-image prediction manifest is pinned."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
from urllib.parse import quote

import cv2
import numpy as np

from scripts import fire_aerial_boreal as aerial
from scripts.fire_feature_maps import store
from scripts.fire_onset import require, fingerprint
from scripts.fire_onset_rank import iou

FROZEN = 'f3b60cc3a92374f023d826cde052fc3c4fc07a601cdd3370735ee5f3f37da7d9'


def decode_mask(raw,size):
    mask = cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_UNCHANGED)
    require(mask is not None and mask.dtype==np.uint8 and mask.shape==tuple(reversed(size))
            and np.all((mask==0)|(mask==255)) and mask.max()==255 and mask.min()==0,
            'Different or invalid aerial mask')
    return mask


def measure(mask,box):
    """Separate trigger, point-in-mask and rectangle agreement. No image counts as a fire."""
    h,w = mask.shape
    x,y,a,b = cv2.boundingRect(mask)
    require(a>0 and b>0,'No smoke reference')
    label = [x/w,y/h,(x+a)/w,(y+b)/h]
    if not box:
        return dict(fired=False,center=False,overlap=0.,coverage=0.,box=None)
    l,t,r,d = box
    require(0<=l<r<=1 and 0<=t<d<=1,'Out of bounds')
    col,row = min(w-1,int((l+r)*w/2)),min(h-1,int((t+d)*h/2))
    # Pixels whose centers fall inside the half-open prediction.
    i,j,k,m = np.ceil(np.array([l,t,r,d])*[w,h,w,h]-.5).astype(int)
    fraction = cv2.countNonZero(mask[j:m,i:k])/cv2.countNonZero(mask) if k>i and m>j else 0.
    return dict(fired=True,center=bool(mask[row,col]),overlap=iou(box,label),coverage=fraction,box=box)


def summary(rows):
    result = {}
    for model in (*aerial.NAMES,'consensus'):
        observed = [r['results'][model] for r in rows]
        result[model] = dict(total=len(observed),fired=sum(r['fired'] for r in observed),
                             center=sum(r['center'] for r in observed),
                             overlap=sum(r['overlap']>=.5 for r in observed),
                             mean_coverage=sum(r['coverage'] for r in observed)/len(observed))
    return result


def review(root,channel):
    require(channel in ('sam_masks','manual_masks'),'Unknown assessment source')
    records = list(aerial.verified(root,FROZEN))
    inventory = aerial.catalog(root)
    rows = []
    counter = Counter()
    for item,prediction in records:
        name,site = item['name'],item['location']
        reference = aerial.original(root,inventory,name,channel)
        mask = decode_mask(reference,prediction['size'])
        marks = {k:measure(mask,box if p>=aerial.CUTOFF else None)
                 for k,(p,box) in prediction['detectors'].items()}
        marks['consensus'] = measure(mask,prediction['consensus'])
        counter[site] += 1
        rows.append(dict(key=item['key'],name=name,site=site,number=counter[site],
                         results=marks,mask=fingerprint(reference)))
    require(counter==aerial.SITES,'Incomplete test series')
    return dict(frozen=FROZEN,mask_source=channel,evaluator=fingerprint(Path(__file__).read_bytes()),
                summary=summary(rows),by_site={s:summary([r for r in rows if r['site']==s])
                                               for s in aerial.SITES},rows=rows)


def publish(root,report):
    directory = root/aerial.HOME
    channel = report['mask_source']
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    require(template.count('__VIEWS__')==1,'Unexpected aerial review template')
    def link(group,name):
        source = root/aerial.SOURCE/'subset-C/test'/group/name
        return quote(os.path.relpath(source,directory))
    views = [dict(site=r['site'],number=r['number'],results=r['results'],
                  image=link('images',r['name']+'.jpg'),mask=link(channel,r['name']+'.png'))
             for r in report['rows']]
    payload = json.dumps(dict(rows=views,channel=channel),allow_nan=False).replace('<',r'\u003c')
    html = template.replace('__VIEWS__',payload)
    title = '无人机烟羽对照' if channel=='sam_masks' else '无人机烟羽人工标注对照'
    return store(directory/(title+'.html'),html.encode())


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--manual',action='store_true')
    parser.add_argument('--gallery',action='store_true')
    args = parser.parse_args()
    root = args.root.resolve()
    masks = 'manual_masks' if args.manual else 'sam_masks'
    result = review(root,masks)
    print(aerial.seal(root/aerial.HOME/(masks+'.json'),result))
    for k,r in result['summary'].items():
        print(k,r)
    if args.gallery:
        print(publish(root,result))
