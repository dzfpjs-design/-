"""Build retrospective training timelines without ever sampling test cameras."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import os
import json

from scripts.fire_pair_background import INPUTS, read, checked
from scripts.fire_pair_data import BASE, LABELS, catalog, freeze, nearest, station, sha


def choose(group, rows, frames, excluded):
    """Declared sparse positive slots plus a longer interval of ordinary background."""
    anchors={r['current']['stamp']-r['t'] for r in rows}
    if len(anchors)!=1:
        raise ValueError('Inconsistent onset')
    onset=anchors.pop()
    if any(item['stamp']-t!=onset for t,item in frames.items()):
        raise ValueError('Different acquisition')
    labeled={r['t']:r['box'] for r in rows if r['box']}
    targets={r['t'] for r in rows}
    targets.update(filter(lambda t:t is not None,(nearest(frames,n,30) for n in range(-1500,-600,120))))
    required=set(targets)
    for t in targets:
        for k in range(1,4):
            past=nearest(frames,t-k*300,45)
            if past is not None:
                required.add(past)
    result=[]
    for t in sorted(required):
        item=frames[t]
        if group+'/'+item['name'][:-4] in excluded:
            continue
        # A positive without a validated box must never train the negative class.
        use=t in targets and (t<0 or t in labeled)
        result.append(dict(group=group,site=station(group),event=group[:8],
                           t=t,stamp=item['stamp'],file=f"frames/{group}/{item['name']}",
                           href=item['href'],box=labeled.get(t),target=use))
    return result


def build(root,folder,download,plan_only=False):
    labels=root/'labels'
    omit=set(checked(labels/'anshumand-omit_mislabeled.txt',LABELS['anshumand-omit_mislabeled.txt']).decode().split())
    seen_site={}
    owner={}
    tasks=[]
    for split in ('test','unseen_date','train','valid'):
        rows=json.loads(checked(folder/(split+'.json'),INPUTS[split]))
        buckets=defaultdict(list)
        for r in rows:
            for k in ('current','reference'):
                if owner.setdefault(r[k]['digest'],split)!=split:
                    raise ValueError('Cross-fold image')
            if split!='unseen_date' and seen_site.setdefault(station(r['group']),split)!=split:
                raise ValueError('Cross-fold site')
            buckets[r['group']].append(r)
        if split not in ('train','valid'):
            continue
        for group,data in sorted(buckets.items()):
            seq=catalog((root/'catalog'/group/'index.html').read_text())
            tasks.extend(dict(**r,split=split) for r in choose(group,data,seq,omit))
    out=folder/'history'
    out.mkdir(parents=True,exist_ok=True,mode=0o700)
    freeze(out/'requests.json',tasks)
    need=sum(not (root/r['file']).exists() for r in tasks)
    print('source frames',len(tasks),'missing',need,flush=True)
    if plan_only:
        return
    def fetch(task):
        url=BASE+task['group']+'/'+task['href']
        return read(root,task['file'],url,task['stamp'],download)

    results=defaultdict(list)
    with ThreadPoolExecutor(3) as pool:
        for i,(r,info) in enumerate(zip(tasks,pool.map(fetch,tasks),strict=True),1):
            split=r['split']
            if owner.setdefault(info['digest'],split)!=split:
                raise ValueError('Duplicate in another split')
            results[split].append({**r,**info})
            if i%100==0:
                print(i,len(tasks),flush=True)
    for split,rows in results.items():
        freeze(out/(split+'.json'),rows)
        print(split,len(rows),sum(r['target'] for r in rows),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('folder',type=Path)
    p.add_argument('--download',action='store_true')
    p.add_argument('--plan-only',action='store_true')
    build(**vars(p.parse_args()))
