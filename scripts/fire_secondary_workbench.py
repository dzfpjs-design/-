"""Build private, labelled workbench test cases after the open-development comparison."""
import argparse
from collections import Counter
import os
from pathlib import Path

from generic_agents.fire_sparse import background,same_scene
from generic_agents.fire_watch_focus import separate_detail
from scripts import fire_secondary_regions as regions, fire_secondary_capture as capture
from scripts import fire_secondary_history as past, fire_semantic_local as local, fire_semantic_score as truth
from scripts.fire_semantic_inputs import DAYS, load, require, store
from scripts.fire_stream_gaps import iou


def pending(root,work,out,manifest,cases,requests,meta):
    """Upper bound. Ignore review decisions, reminder slots and actual poll scheduling."""
    base = root/'连续视频/网关逐帧复核/stills'
    days = {r['key']:r for file,h in load(base/'sealed.json',DAYS)['parts'].items()
            for r in load(base/file,h)['rows']}
    summary,records = Counter(),[]
    for key,sequence in past.timeline(cases).items():
        for i,(t,current,_) in enumerate(sequence):
            if current not in manifest['frames']:
                continue
            name,j = current.rsplit('/',1)
            item = manifest['frames'][current]
            row = cases[name][int(j)]
            role = ('days' if key=='fixed_days' else 'clear' if row['onset'] is None
                    else 'prior' if row['onset']<0 else 'at' if row['onset']==0 else 'after')
            new = dict(smoke_probability=row['primary'],secondary_score=row['secondary'],
                       secondary_box=item['crop'],category='weak',alarm=False,follow_up=False,
                       visibility='detail',observation_issue='single_frame')
            candidates = []
            for index in reversed(range(i)):
                when,last,oid = sequence[index]
                if t-when>120:
                    break
                if t-when<2:
                    continue
                feed,n = last.rsplit('/',1)
                older = cases[feed][int(n)]
                old = requests[oid]
                features = dict(smoke_probability=older['primary'],secondary_score=older['secondary'],
                                box=old['crop'],threshold=.5,follow_up=False)
                if not separate_detail(features,new):
                    continue
                if role=='days':
                    old = capture.encoded_photo(root,work,out,old,days[old['sha']])
                scenes = [background(local.read(root,out,f),bounds=(1920,1080)) for f in (old,item)]
                if same_scene(*scenes):
                    candidates.append(last)
            if candidates:
                summary[role] += 1
                if role=='at':
                    summary['aligned'] += any(iou(item['crop'],b)>=.5 for b in meta[key]['refs'])
                records.append(dict(current=current,previous=candidates,role=role))
    return dict(summary=dict(summary),records=records,upper_bound=True,field=False)


def run(root,work,out):
    manifest,_,_,cases,requests = regions.inputs(root,work,out)
    values,_ = regions.results(out,manifest,past.REGIONS)
    meta = truth.annotations(root,cases,requests)
    potential = pending(root,work,out,manifest,cases,requests,meta)
    print('potential',store(out/'potential.json',potential))
    rows = []
    for k,v in values.items():
        if not k.startswith('camera/'):
            continue
        name,index = k.rsplit('/',1)
        row = cases[name][int(index)]
        if row['onset'] not in (None,0):
            continue
        refs = meta.get(name,{}).get('refs',[])
        item = manifest['frames'][k]
        aligned = any(iou(item['crop'],b)>=.5 for b in refs)
        if row['onset']==0 and not aligned:
            continue
        require(requests[row['id']]['sha']==item['sha'],'Different camera input')
        rows.append(dict(file=str(root/item['file']),sha=item['sha'],primary=row['primary'],
                         secondary=row['secondary'],box=item['crop'],label='smoke' if aligned else 'clear',
                         refs=refs,selected=v>0))
    rows.sort(key=lambda r:(not r['selected'],r['label']=='clear',r['sha']))
    print('examples',store(out/'browser.json',rows))
    target, = [r for r in potential['records'] if r['role']=='at']
    name,index = target['current'].rsplit('/',1)
    i = int(index)
    require(i>0 and target['previous']==[f'{name}/{i-1}'] and cases[name][i-1]['onset']==-60
            and not meta[name]['left_refs'],'Changed camera pair')
    pair = []
    for r in cases[name][i-1:i+1]:
        item = requests[r['id']]
        pair.append(dict(file=str(root/item['file']),sha=item['sha'],primary=r['primary'],
                         secondary=r['secondary'],time=r['onset']))
    print('pair',store(out/'pair.json',dict(pictures=pair,box=manifest['frames'][target['current']]['crop'],
                                            refs=meta[name]['refs'])))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','out'):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.out.resolve())
