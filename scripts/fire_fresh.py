"""Validate additional view sequences, seal image inputs and keep labels physically separate."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import math
import os

from scripts.fire_fresh_source import catalog, freeze, read, require, sha, prior
from scripts.fire_fresh_original import compare


# Earlier work inspected metadata for these three dates, even though no model scored them.
EXTRA_EXCLUSIONS={'20180726','20180728','20200806'}


def yolo(text):
    boxes=[]
    for line in text.strip().splitlines():
        cls,sx,sy,sw,sh=line.split()
        x,y,w,h=map(float,(sx,sy,sw,sh))
        coords=[x-w/2,y-h/2,x+w/2,y+h/2]
        require(cls=='0' and w>0 and h>0 and all(math.isfinite(c) and -1.e-6<=c<=1.000001
                    for c in coords),'Bad public annotation')
        box=[max(0.,min(1.,v)) for v in coords]
        require(box[0]<box[2] and box[1]<box[3],'Degenerate box')
        boxes.append(box)
    return boxes


def truth(digest,event,t,boxes):
    if t<0:
        status='omitted' if boxes or t>=-1 else 'pre_onset'
    elif not boxes:
        status='missing_annotation'
    else:
        status='annotated' if len(boxes)==1 else 'multiple'
    return dict(digest=digest,event=event,t=t,box_status=status,boxes=boxes,
                box=boxes[0] if status=='annotated' else None)


def reconcile(seq,images,labels):
    clocks={row['stamp'] for row in seq.values()}
    require(len(clocks)==len(seq)==len(images) and clocks=={r['stamp'] for r in images}
            and len({row['stamp']-t for t,row in seq.items()})==1,
            'Different capture series')
    require({int(t) for t in labels}<=clocks,'Unmatched annotation')
    require(min(map(abs,seq))<=1,'No frame near the archive zero')
    return {r['stamp']:r for r in images}


def old_inventory(root):
    folder=root/'样本库'/'frames'
    old=set()
    for f in folder.glob('*/*.jpg'):
        old.add(sha(f.read_bytes()))
    for stage in ('train','valid','timeline'):
        raw=read(root/'烟羽专用训练'/'history'/(stage+'.json'))
        require(all(r['digest'] in old for r in raw),'Incomplete historical inventory')
    return old


def check(raws,archive,work):
    results=[]
    for info in raws:
        filename=info['path']
        require(len(filename)==68 and filename.endswith('.jpg') and
                all(c in '0123456789abcdef' for c in filename[:-4]),'Unexpected local name')
        raw=(work/'originals'/filename).read_bytes()
        packed=(work/'frames'/(archive[info['stamp']]['digest']+'.jpg')).read_bytes()
        require(sha(raw)==info['digest'] and sha(packed)==archive[info['stamp']]['digest'],'Frame changed')
        size,avg=compare(raw,packed)
        require(avg<4.,'Original and released clip disagree')
        results.append((size,avg))
    return results


def publish(root,work):
    private=work/'truth'
    forbid=prior(root)|EXTRA_EXCLUSIONS
    groups=[g for g in read(private/'groups.json') if g[:8] not in forbid]
    require(len(groups)==len(set(groups))==27,'Review altered group list')
    progress=read(private/'raw-progress.json')
    available={(row['group'],row['stamp']):row for row in progress if 'error' not in row}
    older=old_inventory(root)
    seen=set()
    training=read(root/'烟羽专用训练'/'history'/'train.json')
    trained_views={r['group'].split('_')[-1] for r in training}
    old_views={f.name.split('_')[-1] for f in (root/'样本库'/'frames').iterdir()}
    training_sites={r['site'] for r in training}
    inputs=[]
    answers=[]
    provenance=[]
    def review(group):
        directory=private/group
        seq=catalog((directory/'index.html').read_text())
        labels=read(directory/'labels.json')
        archive=reconcile(seq,read(directory/'images.json'),labels)
        window=sorted((t,v) for t,v in seq.items() if -970<=t<=610)
        originals=[available[group,v['stamp']] for t,v in window]
        checked=check(originals,archive,work)
        require(len({tuple(size) for size,error in checked})==1,'Geometry changed')
        return group,labels,window,originals,checked
    with ThreadPoolExecutor(max_workers=4) as pool:
        for group,labels,window,originals,checked in pool.map(review,sorted(groups)):
            view=group.split('_')[-1]
            site=view.split('-')[0]
            for (t,ref),item,(size,error) in zip(window,originals,checked,strict=True):
                stamp=item['stamp']
                require(stamp==ref['stamp'] and group==item['group'],'Shifted input')
                digest=item['digest']
                require(digest not in seen and digest not in older,'Duplicate image')
                seen.add(digest)
                inputs.append(dict(group=group,site=site,stamp=stamp,digest=digest,size=size,
                                   file='originals/'+item['path']))
                boxes=yolo(labels.get(str(stamp),''))
                answers.append(truth(digest,group[:8],t,boxes))
            provenance.append(dict(group=group,count=len(window),site_seen_training=site in training_sites,
                                   view_seen_training=view in trained_views,view_seen_project=view in old_views,
                                   exact_zero=any(t==0 for t,ref in window),
                                   max_rgb_mae=max(t[1] for t in checked)))
    require(len(inputs)==len(answers)==701,'Unexpected cardinality')
    freeze(private/'provenance.json',provenance)
    freeze(private/'labels.json',answers)
    freeze(work/'inputs.json',inputs)
    index=dict(images=len(inputs),groups=len(groups),source_dates=len({g[:8] for g in groups}),
               earlier_images=len(older),inputs=sha((work/'inputs.json').read_bytes()),
               labels=sha((private/'labels.json').read_bytes()),status=dict(Counter(r['box_status'] for r in answers)))
    freeze(private/'lock.json',index)
    print('frozen',len(inputs),index['inputs'],flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    publish(**vars(parser.parse_args()))
