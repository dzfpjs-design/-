"""Assemble a private, read-only inspector for held-out camera ranking and first-minute localization."""
import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from scripts.fire_vision_cache import frames
from scripts.fire_vision_predict import read
from scripts.fire_vision_compare import fit
from scripts.fire_vision_priority import report
from scripts.fire_pair_train import digest


def local(root,source,r):
    file=(source/r['file']).resolve()
    if not file.is_relative_to(source.resolve()) or not file.is_relative_to(root) or digest(file)!=r['digest']:
        raise ValueError('Invalid archive frame')
    return quote(file.relative_to(root).as_posix())


def material(root,work):
    files=work/'local'
    items=read(files/'review.json')
    overall=read(files/'comparison.json')
    ranks=read(files/'existing.order.json')['outputs']
    measured=report(ranks)
    if measured!=read(files/'existing.summary.json'):
        raise ValueError('Review queue metrics changed')
    images={}
    rank={r['key']:{} for r in ranks}
    for mode in ('raw','score'):
        ordered=sorted(ranks,key=lambda x:(-x[mode],x['key']))
        for pos,r in enumerate(ordered,1):
            rank[r['key']][mode]=pos
    for name,rows in items.items():
        folder,registry=frames(root,name)
        by_key={r['digest']:r for r in registry}
        for s in rows:
            key=s['key']
            early=name=='timeline' and s['gt'] and 0<=s['t']<=60
            if not (early or key in rank):
                continue
            r=by_key[key]
            label=r['group'][-10:]
            if early:
                day=r['event']
                label=day[:4]+'-'+day[4:6]+'-'+day[6:]+'　+'+str(r['t'])+' 秒'
                site=r['group'].split('_')[-1].upper()
            else:
                site=r['group'][:-11].split('_')[-1]
            if key in images:
                raise ValueError('Repeated review item')
            images[key]=dict(source=local(root,folder,r),station=site,title=label,smoke=bool(s['gt']),
                exact=fit(s['dual'],s['gt']),truth=s['gt'],early=bool(early),rank=rank.get(key),
                boxes={p:s[p] for p in ('dual','fine','vision','sage')},eligible=s['eligible'])
    if set(rank)!={k for k,r in images.items() if not r['early']}:
        raise ValueError('Not all prompts are available')
    for r in ranks:
        row=images[r['key']]
        if row['smoke']!=r['smoke'] or row['exact']!=r['located']:
            raise ValueError('Review label mismatch')
    independent=read(files/'matched.single-audit.json')
    source=root/'同源复测'
    additional=[]
    for view,case in zip(read(source/'inputs.json'),independent['details'],strict=True):
        if case['key']!=view['digest'] or case['key'] in images:
            raise ValueError('Unrelated transfer sample')
        additional.append(dict(source=local(root,source,view),station=view['view'],
            title=view['source_date'],smoke=bool(case['truth']),truth=case['truth'],
            paired=case['split']!='pool',boxes=dict(dual=case['base'],vision=case['vision'],combined=case['added'])))
    return dict(rows=list(images.values()),raw=measured['raw'],score=measured['score'],early=overall['early'],
                external=additional,comparison=independent['summary']['all'])


def present(root,work):
    data=material(root.resolve(),work)
    template=Path(__file__).with_suffix('.html').read_text(encoding='utf8')
    encoded=json.dumps(data,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    target=root/'烟羽提示复核.html'
    if target.is_symlink():
        raise ValueError('Unexpected destination')
    with NamedTemporaryFile('w',encoding='utf-8',dir=root,delete=False) as tmp:
        tmp.write(template.replace('/*PAYLOAD*/',encoded))
    os.replace(tmp.name,target)
    print('review images',len(data['rows']))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('work',type=Path)
    present(**vars(p.parse_args()))
