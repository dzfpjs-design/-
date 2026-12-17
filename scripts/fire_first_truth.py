"""Keep separately sourced, metadata-inspected July 2018 cases outside the newer evaluation."""
import argparse
import os
from pathlib import Path

from scripts.fire_fresh_source import catalog, freeze, hf, read, require, sha
from scripts.fire_fresh import check, old_inventory, reconcile, truth
from scripts.fire_pair_data import LABELS, station

GROUPS = ('20180726_FIRE_so-n-mobo-c', '20180726_FIRE_so-w-mobo-c',
          '20180728_FIRE_smer-tcs9-mobo-c')
ORIGINAL = 'b7d05f674809fe5093ebd7f7c7be0a432b1ba42e08f9205255838b1aec3f36c1'
TRUTH = 'f1368af75dd7e948be3ea207768fb425836c05711041079c1e3c53aabe99079c'


def verified(path, pin):
    raw=path.read_bytes()
    require(sha(raw)==pin,'Source drift: '+path.name)
    return raw


def converted(key, catalog_boxes, omit, size):
    """Only accept a direct source-frame lookup. Never use the nearest marked row."""
    if key in omit or key not in catalog_boxes:
        return []
    x,y,r,b=catalog_boxes[key]
    width,height=size
    require(all(type(v) is int for v in (x,y,r,b)) and 0<=x<r<=width and 0<=y<b<=height,
            'Annotation outside original image')
    return [[x/width,y/height,r/width,b/height]]


def rows(seq,group,files):
    require(len(files)==len({v['stamp'] for v in files}), 'Duplicate source clock')
    lookup={v['stamp']:v for v in files}
    require(all(v['group']==group and 'error' not in v for v in files),'Wrong camera')
    pairs=[]
    for t in range(-960,601,60):
        frame=seq.get(t)
        require(frame is not None and frame['stamp'] in lookup,'Incomplete minute')
        item=lookup[frame['stamp']]
        require(item['path']==sha((group+'/'+frame['name']).encode())+'.jpg','Original identity')
        pairs.append((t,item,group+'/'+frame['name'][:-4]))
    return pairs


def publish(root,work):
    source=root/'新增序列'/'hpwren'
    private=source/'truth'
    labels=root/'样本库'/'labels'
    verified(source/'inputs.json',ORIGINAL)
    verified(private/'labels.json',TRUTH)
    for name,pin in LABELS.items():
        verified(labels/name,pin)
    omit=set((labels/'anshumand-omit_mislabeled.txt').read_text().split())
    bad=set((labels/'anshumand-mislabeled_fires.txt').read_text().split())
    annotations=read(labels/'all_boxes.json')
    original=read(private/'raw-progress.json')
    prior=old_inventory(root)
    earlier=read(source/'inputs.json')
    prior.update(r['digest'] for r in earlier)
    disallowed={r['group'][:8] for r in earlier}
    for name in ('train','valid','timeline'):
        old=read(root/'烟羽专用训练'/'history'/(name+'.json'))
        disallowed.update(r['group'][:8] for r in old)
    for name in ('manifest','holdout','development'):
        disallowed.update(r['group'][:8] for r in read(root/'样本库'/(name+'.json')))
    dest=work/'extra'
    (dest/'frames').mkdir(parents=True,exist_ok=True)
    (dest/'truth').mkdir(exist_ok=True)
    inputs=[]
    answers=[]
    audit=[]
    for group in GROUPS:
        require(group not in bad and group[:8] not in disallowed,'Previously used or invalid date')
        folder=private/group
        seq=catalog((folder/'index.html').read_text())
        index=reconcile(seq,read(folder/'images.json'),read(folder/'labels.json'))
        pairs=rows(seq,group,[v for v in original if v['group']==group])
        matched=check([v for _,v,_ in pairs],index,source)
        for (t,row,key),(size,mae) in zip(pairs,matched,strict=True):
            digest=row['digest']
            require(digest not in prior,'Repeated original')
            prior.add(digest)
            boxes=converted(key,annotations,omit,size)
            require((t<0 and not boxes) or (t>=0 and boxes),'Timeline needs independent verification')
            file='frames/'+digest+'.jpg'
            path=dest/file
            raw=verified(source/'originals'/row['path'],digest)
            if path.is_file():
                verified(path,digest)
            else:
                hf.save(path,raw)
            inputs.append(dict(group=group,site=station(group),stamp=row['stamp'],
                               file=file,digest=digest,size=size))
            answers.append(truth(digest,group[:8],t,boxes))
            audit.append(dict(digest=digest,archive_key=key,rgb_mae=mae))
    require(len(answers)==len(inputs)==81,'Incomplete extra clips')
    freeze(dest/'truth'/'links.json',audit)
    freeze(dest/'truth'/'labels.json',answers)
    freeze(dest/'inputs.json',inputs)
    record=dict(inputs=sha((dest/'inputs.json').read_bytes()),labels=sha((dest/'truth'/'labels.json').read_bytes()),
                archive=LABELS['all_boxes.json'],previous_metadata=True,independent_incidents=False)
    freeze(dest/'truth'/'lock.json',record)
    print(record['inputs'],record['labels'])


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    publish(**vars(parser.parse_args()))
