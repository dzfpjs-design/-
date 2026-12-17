"""Audit separated decisions; neither historical recall nor negative snippets are a live rate."""
from collections import Counter,defaultdict
from pathlib import Path
import argparse
import json
import os
from scripts.fire_fine_data import manifest, references
from scripts.fire_fine_predict import seal, candidates, calibrated
from scripts.fire_fine_stress import inputs as stress_inputs
from scripts.fire_fine_controls import FRENCH_CONTROLS
from scripts.fire_pair_data import freeze,sha
from scripts.fire_pair_background import checked
from scripts.fire_history_score import quality,ANSWERS
from scripts.fire_history_views import fingerprint

NEW = '8ed5730e135044c01135d4e2360eb585c3ed3c414545b1ac212489df2c7ac40f'
KEY = '94e3b5a8b510ae61634e03507f6320dabebd8f5296727a3b277e61a9ccc0a6cc'
BASE = dict(timeline='9745f505672c30080dbe2866d6e0afaba05ca8e7d3bee75dbca3d1b18bfaa28d',
        new='5ec5584626951c3065c424a030b38d64c346f79f888bf15ecf272d020d36294a',
        stress='1628da3240b8743ba499f452d3b08d7aa1760b54f2eb1a4833a58667de326861')
BASE['external.inputs']='39dd46dbb93d26ac64fc07c0c643268d606e0871defd5ea1abaf237574087e42'
CONTROL_OUTPUT='d63541917109f60b09d24a698a7fd93a3ce18f27c2315d1ec6448f2601587ca3'
POLICIES=('dual','fine','combined')


def read(path):
    return json.loads(path.read_bytes())


def outcomes(chosen, limit, base):
    fine = chosen['box'] if chosen and chosen['score']>limit else None
    return dict(dual=base,fine=fine,combined=base or fine)


def verify(name,inputs,identity,reference,work,version,limit):
    baseline = json.loads(checked(reference,BASE[name]))
    by_key = {b['key']:b for b in baseline}
    if not len(baseline)==len(by_key)==len(inputs):
        raise ValueError('Incomplete baseline')
    forecast = read(work/(name+'.json'))
    if (forecast['weights']!=version['model'] or forecast['configuration']!=fingerprint(version)
        or forecast['inputs']!=identity or forecast['limit']!=limit
        or fingerprint(forecast['outputs'])!=forecast['checksum']):
        raise ValueError('Forecast drift')
    groups = defaultdict(list)
    for r in inputs:
        b = by_key[r['digest']]
        if r['group']!=b['group'] or r['stamp']!=b['stamp']:
            raise ValueError('Comparator camera or time changed')
        groups[r['group']].append(r)
    windows = {k:references(sorted(rows,key=lambda x:x['stamp'])) for k,rows in groups.items()}
    expected = {r['digest']:r for r in inputs if r.get('target',True)}
    results = []
    for f in forecast['outputs']:
        r = expected.pop(f['key'])
        prev = windows[r['group']][r['stamp']]
        if (f['group']!=r['group'] or f['stamp']!=r['stamp'] or f['history']!=prev
            or (len(prev)<2)!=(f['state']=='history')
            or (f['state']=='ready')!=(f['options'] is not None)
            or f['state'] not in ('history','ready','unstable')):
            raise ValueError('Wrong history')
        ranked = candidates(f['options']) if f['options'] else []
        if (ranked[0] if ranked else None)!=f['choice']:
            raise ValueError('Changed candidate ordering')
        results.append(dict(row=r,state=f['state'],options=f['options'],
                            **outcomes(f['choice'],limit,by_key[f['key']]['dual'])))
    if expected:
        raise ValueError('Missing abstentions')
    return results


def statistics(rows, group_by='group'):
    def count(items):
        return len({x['row'][group_by] for x in items})
    positives=[x for x in rows if x['boxes']]
    negative=[x for x in rows if x['background']]
    first=[x for x in positives if 0<=x['row'].get('t',-1)<=60]
    results=dict(frames=len(rows),positive=len(positives),groups=count(positives),
                 early=count(first),background=len(negative),states=dict(Counter(x['state'] for x in rows)))
    for key in POLICIES:
        located=[x for x in positives if quality(x[key],x['boxes'])>=.5]
        quick=[x for x in first if quality(x[key],x['boxes'])>=.5]
        before=[x for x in negative if x[key]]
        results[key]=dict(located=count(located),early=count(quick),frames=len(located),
            before=len(before),before_groups=count(before),prompts=sum(bool(x[key]) for x in rows))
    missed=[x for x in positives if quality(x['dual'],x['boxes'])<.5]
    results['misses']=len(missed)
    results['ineffective']=sum(x['state']!='ready' for x in missed)
    results['no_candidate']=sum(x['state']=='ready' and not any(
        quality(b[1:],x['boxes'])>=.5 for h in x['options'] for b in h) for x in missed)
    return results


def controls(source,output,occupied,additional_days):
    frozen=json.loads(checked(source/'manifest.json',FRENCH_CONTROLS))
    predictions=json.loads(checked(output/'controls.json',CONTROL_OUTPUT))
    data=[]
    for row,score in zip(frozen,predictions,strict=True):
        path=(source/row['file']).resolve()
        if (row['truth']!=0 or row['sha256']!=score['key'] or score['key'] in occupied
                or not path.is_relative_to(source.resolve()) or sha(path.read_bytes())!=score['key']):
            raise ValueError('Invalid background sample')
        data.append((row,score))
    def summarize(part):
        return dict(n=len(part),primary=sum(p['alarm'] for r,p in part),
            secondary=sum(p['secondary']>=.5 for r,p in part),dual=sum(p['follow'] for r,p in part),
            dates=len({r['source_date'] for r,p in part if p['follow']}))
    return dict(all=summarize(data),same_view=summarize([p for p in data if p[0]['same_view_as_positive']]),
        other_dates=summarize([p for p in data if p[0]['source_date'] not in additional_days]))


def evaluate(folder,output,france,extra,background):
    device=read(output/'protocol.json')['device']
    config,_=seal(output,device)
    threshold=calibrated(output)
    extra_rows=json.loads(checked(extra/'inputs.json',NEW))
    input_rows={'timeline':manifest(folder,'timeline'),'external.inputs':manifest(folder,'external.inputs'),
                'new':extra_rows,'stress':stress_inputs(background)}
    known={r['digest'] for k in ('train','valid') for r in manifest(folder,k)}
    forecasts={}
    for k,rows in input_rows.items():
        if len({r['digest'] for r in rows}-known)!=len(rows):
            raise ValueError('Cross-sample duplicate')
        known.update(r['digest'] for r in rows)
        where={'timeline':folder/'test','external.inputs':folder/'external'}.get(k,output/k)
        reference=where.with_suffix('.baseline.json')
        path = {'new':extra/'inputs.json','stress':output/'stress.inputs.json'}.get(k,folder/(k+'.json'))
        forecasts[k]=verify(k,rows,sha(path.read_bytes()),reference,output,config,threshold)
    old={r['sha256']:r['boxes'] for r in json.loads(checked(france/'annotations.json',ANSWERS))}
    labels=json.loads(checked(extra/'labels.json',KEY))
    new={x['digest']:x['boxes'] for x,r in zip(labels,extra_rows,strict=True) if x['digest']==r['digest']}
    if len(new)!=len(extra_rows):
        raise ValueError('Wrong validation images')
    for name,frames in forecasts.items():
        for item in frames:
            r=item['row']
            item['background']=r.get('box_status')=='pre_onset'
            if name in ('new','external.inputs'):
                item['boxes']=(new if name=='new' else old)[r['digest']]
                if not item['boxes']:
                    raise ValueError('Unknown target')
            else:
                item['boxes']=[r['box']] if r.get('box_status')=='annotated' else []
    report = {name:statistics(data) for name,data in forecasts.items()}
    archive=forecasts['timeline']
    report['ready']=statistics([r for r in archive if r['state']=='ready'])
    report['days']=statistics(archive,group_by='event')
    report['new_controls']=controls(background,output,known,{r['group'][-10:] for r in extra_rows})
    freeze(output/'score.json',report)
    return report,forecasts


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('folder','output','france','extra','background'):
        p.add_argument(name,type=Path)
    summary,_=evaluate(**vars(p.parse_args()))
    for key,r in summary.items():
        if key=='new_controls':
            print(key,r['all'])
        else:
            print(key,r['groups'],r['early'],r['background'],
                  *(tuple(r[policy].values()) for policy in POLICIES))
