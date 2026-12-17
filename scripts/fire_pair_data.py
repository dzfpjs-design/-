"""Private, non-commercial research on registered pairs from the FIgLib archive."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import unquote

from PIL import Image
from scripts.fire_corpus import BASE, request, save, sha

TEST = {'om','lp','bm'}
VALID = {'bl','mg','mw'}
LABELS = {
    'all_boxes.json':'54c2b65a0981ee0f37c5d1f148d26069ea23818c7499a14eda674bc6d20886af',
    'anshumand-mislabeled_fires.txt':'200457e8d79653ab1b0c82b930c5a5fc0d20b17ea71cbb057c18a62c4935f647',
    'anshumand-omit_mislabeled.txt':'8703386993202cf861fd036357736308ae64db5c478901cce0fb331fb8234d96'}
SPLITS = ('train','valid','test','unseen_date')
GROUP = re.compile(r'20\d{6}_[\w-]+',re.ASCII)
IMAGE = re.compile(r'(\d{10})_([+-]\d{5})\.jpg')


def station(group):
    if not GROUP.fullmatch(group):
        raise ValueError('Invalid group')
    return group.replace('_FIRE-smer-', '_FIRE_smer-').split('_')[-1].split('-')[0].lower()


def date(group):
    return datetime.strptime(group[:8],'%Y%m%d').date().toordinal()


def catalog(html):
    frames={}
    for href in re.findall(r'href=[\'"]?(\d{10}_(?:%2B|[+-])\d{5}\.jpg)',html,re.I):
        name=unquote(href)
        stamp,delta=map(int,IMAGE.fullmatch(name).groups())
        if delta in frames and frames[delta]['name']!=name:
            raise ValueError('Ambiguous timestamp')
        frames[delta]=dict(name=name,href=href,stamp=stamp)
    if len({d['stamp']-dt for dt,d in frames.items()})!=1:
        raise ValueError('Timebase changed')
    return frames


def nearest(times, offset, tolerance):
    return min((k for k in times if abs(k-offset)<=tolerance),
               key=lambda k:(abs(k-offset),k),default=None)


def pairs(group, frames, truth, omit, split):
    # Use the same rule before and after onset. No future frame or event
    # start time is supplied to the detector. A missing annotation is unknown.
    rows=[]
    targets=[-300,-60,0,60,120,180,600]
    if split=='train':
        targets.extend([240,300,420])
    seen=set()
    for target in targets:
        t=nearest((k for k in frames if (k<0)==(target<0)),target,45)
        if t is None or t in seen:
            continue
        seen.add(t)
        before=nearest(frames,t-300,45)
        if before is None:
            continue
        def ident(k):
            return group+'/'+frames[k]['name'][:-4]
        if {ident(t),ident(before)} & omit:
            continue
        label=truth.get(ident(t))
        if t>=0 and label is None and split=='train':
            continue
        if t<0 and label is not None:
            raise ValueError('Contradictory archive time')
        rows.append(dict(split=split,site=station(group),group=group,event=group[:8],
                         t=t,dt=t-before,current=frames[t],reference=frames[before],box=label))
    return sorted(rows,key=lambda r:r['t'])


def allocate(entries):
    # Hold all cameras of 20 June 2019 outside train, even where the
    # station itself is known. This is reported separately as one event.
    sets={k:[] for k in SPLITS}
    assigned=[]
    for split in reversed(SPLITS):
        for group,onset in sorted(entries.items()):
            s=station(group)
            target=('unseen_date' if group.startswith('20190620_') else 'test' if s in TEST
                    else 'valid' if s in VALID else 'train')
            if target!=split:
                continue
            if any(kind!=split and (abs(day-date(group))<2 or abs(stamp-onset)<36*3600)
                   for day,stamp,kind in assigned):
                continue
            sets[split].append(group)
            assigned.append((date(group),onset,split))
    return sets


def plan(root, download):
    labels=root/'labels'
    for file,expected in LABELS.items():
        if sha((labels/file).read_bytes())!=expected:
            raise ValueError('Review changed annotation inputs')
    truth=json.loads((labels/'all_boxes.json').read_text())
    ignore=set((labels/'anshumand-mislabeled_fires.txt').read_text().split())
    omit=set((labels/'anshumand-omit_mislabeled.txt').read_text().split())
    groups=sorted({k.split('/')[0] for k in truth if k not in omit}-ignore)
    frames={}
    rejected={}
    for group in groups:
        station(group)
        if any(word in group.lower() for word in ('house','drills','vegmgmt')):
            rejected[group]='different target'
            continue
        path=root/'catalog'/group/'index.html'
        if download and not path.exists():
            request(BASE+group+'/index.html',path)
        try:
            seq=catalog(path.read_text())
        except ValueError:
            rejected[group]='timebase'
            continue
        if not any(group+'/'+v['name'][:-4] in truth and group+'/'+v['name'][:-4] not in omit
                   for t,v in seq.items() if 0<=t<=645):
            rejected[group]='no early annotations'
            continue
        frames[group]=seq
    starts={g:next(v['stamp']-k for k,v in seq.items()) for g,seq in frames.items()}
    selected=allocate(starts)
    rows=[]
    for split in SPLITS:
        for group in selected[split]:
            samples=pairs(group,frames[group],truth,omit,split)
            if not any(r['box'] for r in samples):
                rejected[group]='no annotated pairs'
                continue
            rows+=samples
    for group in set(groups)-{r['group'] for r in rows}:
        rejected.setdefault(group,'time buffer or other station in same event')
    return dict(samples=rows,rejected=rejected)


def fetch(root,folder,protocol,download):
    def read(key):
        group,href=key
        filename=unquote(href)
        if not GROUP.fullmatch(group) or not IMAGE.fullmatch(filename):
            raise ValueError('Unexpected sample')
        file=root/'frames'/group/filename
        if not file.is_file() and not download:
            raise FileNotFoundError(filename)
        for attempt in range(3):
            try:
                raw=request(BASE+group+'/'+href,file,jpeg=True)
                break
            except subprocess.CalledProcessError as exc:
                if exc.returncode not in (18,28,35,56,92) or attempt==2:
                    raise
                time.sleep(1+attempt)
        with Image.open(file) as im:
            return dict(file=file.relative_to(root).as_posix(),digest=sha(raw),size=list(im.size))

    def attempt(key):
        try:
            return key,read(key)
        except Exception as err:
            return key,type(err).__name__

    rows=[]
    owners={}
    for split in SPLITS:
        subset=[r for r in protocol['samples'] if r['split']==split]
        keys=sorted({(r['group'],r[k]['href']) for r in subset for k in ('current','reference')})
        files={}
        with ThreadPoolExecutor(4) as pool:
            for key,item in pool.map(attempt,keys):
                files[key]=item
                if len(files)%25==0:
                    print(split,len(files),'/',len(keys),flush=True)
        failures=[(list(k),v) for k,v in files.items() if not isinstance(v,dict)]
        if failures:
            save(folder/(split+'.failures.json'),failures)
            raise RuntimeError(f'{len(failures)} missing inputs in {split}')
        (folder/(split+'.failures.json')).unlink(missing_ok=True)
        for raw in subset:
            row=raw.copy()
            for k in ('current','reference'):
                val=files[(raw['group'],raw[k]['href'])]
                if owners.setdefault(val['digest'],split)!=split:
                    raise ValueError('Frame leakage')
                row[k]=dict(stamp=raw[k]['stamp'],**val)
            if (row['current']['size']!=row['reference']['size']
                    or row['current']['digest']==row['reference']['digest']):
                raise ValueError('Incompatible or stale pair')
            if row['box']:
                w,h=row['current']['size']
                x,y,r,b=row['box']
                if not (0<=x<r<=w and 0<=y<b<=h):
                    raise ValueError('Annotation outside image '+row['group'])
                row['box']=[x/w,y/h,r/w,b/h]
            rows.append(row)
        manifest=[r for r in rows if r['split']==split]
        out=folder/(split+'.json')
        freeze(out,manifest)
        print(split,'pairs',len(manifest),'events',len({r['event'] for r in manifest}),flush=True)


def freeze(path,data):
    if path.exists():
        if json.loads(path.read_bytes())!=data:
            raise ValueError('Sealed inputs changed. Choose a new experiment.')
    else:
        save(path,data)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('folder',type=Path)
    p.add_argument('--download',action='store_true')
    p.add_argument('--plan-only',action='store_true')
    args=p.parse_args()
    args.folder.mkdir(parents=True,exist_ok=True)
    data=plan(args.root,args.download)
    freeze(args.folder/'plan.json',data)
    print(Counter(r['split'] for r in data['samples']),flush=True)
    if not args.plan_only:
        fetch(args.root,args.folder,data,args.download)
