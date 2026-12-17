"""Keep detector geometry ceilings, controls, operator load and early localization distinct."""
from collections import Counter
import argparse
from pathlib import Path

import numpy as np

from scripts import fire_lens_series as series, fire_lens_features as inputs, fire_lens_rank as ranking
from scripts import fire_rise_joint as reference
from scripts.fire_onset import lock, require, read, serialize, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_plume_inputs import file_sha
from scripts.fire_plume_results import centered, assess

FROZEN='1c67cb9ec09f43c54e6c9d23681c4f15b4a0e0695ae571784a944469039a5f17'
REPLAY='060d2a5cf2ada77c955b2a6be1bd9a6da7afb63aa469631b00d72b3736f34c6a'
CLOCK='d7138cde39918ec160b95273f9e19595c2e8ddd98cc4667408245f15c8feda53'
POLICIES=('base','paired','strict','contrast')


def matched(rows):
    pairs={}
    for r in rows:
        pairs.setdefault(r['pair'],[]).append(r)
    for pos,controls in pairs.items():
        require(len(controls)==2,'Bad pair size')
        p,c=sorted(controls,key=lambda r:-r['seconds'])
        require(p['key']==pos and bool(p['boxes']) and not c['boxes'] and p['key']!=c['key']
                and 0<=p['seconds']<=60 and -780<=c['seconds']<=-420
                and all(p[k]==c[k] for k in ('site','group','part')), 'Invalid paired observation')
    return pairs


def check_split(groups):
    dates,images=set(),set()
    for entries,labels in groups:
        keys={e['key'] for e,_ in entries}
        all_keys=keys | {x for e,_ in entries for x in e['refs']}
        subset={v['group'][:8] for v in labels}
        require(not (dates&subset or images&all_keys),'Development and replay overlap')
        require(keys=={v['key'] for v in labels} and len(labels)==len(keys),'Missing or repeated label')
        matched(labels)
        dates.update(subset)
        images.update(all_keys)


def load_pairs(folder):
    inventory=read(folder/'inventory.json',inputs.SEALED[folder.name][0])
    return inputs.opened(folder),read(folder/'labels.json',inventory['files']['labels'])


def level(array,truth):
    high=float(array[:,4].max(initial=0))
    if not truth or not len(array):
        return 0.,high,0.
    aligned=inputs.overlap(array,np.asarray(truth,np.float64)).max(1)>=.5
    hit=float(array[aligned,4].max(initial=0))
    return hit,high,high if aligned[array[:,4].argmax()] else 0.


def paired_audit(folder,entries,truth):
    known={r['key']:r for r in truth}
    reports={m:Counter() for m in (*inputs.detect.MODES,'dual','union')}
    for row,record in entries:
        boxes=known[row['key']]['boxes']
        values={k:level(v,boxes) for k,v in inputs.dense(folder,row,record).items()}
        for tag in reports:
            names={'dual':('primary','secondary'),'union':list(values)}.get(tag,[tag])
            hit,best,top=np.max([values.get(m,(0.,0.,0.)) for m in names],axis=0).tolist()
            if boxes:
                reports[tag].update(frames=1,available=int(tag in values or tag in ('union','dual')),
                    geometry=int(hit>=1.e-7),at_001=int(hit>=.001),at_01=int(hit>=.01),
                    at_10=int(hit>=.1),at_50=int(hit>=.5),top_50=int(top>=.5))
            else:
                reports[tag].update(controls=1,prior_10=int(best>=.1),prior_50=int(best>=.5))
    return {k:dict(v) for k,v in reports.items()}


def check_model(dest,inputs_and_labels):
    rank=dest/'rank'
    model=read(rank/'frozen.json',FROZEN)
    plan=read(rank/'plan.json',model['plan'])
    require(plan['code']==file_sha(Path(ranking.__file__)),'Changed ranker')
    for i,digest in enumerate(model['files']):
        require(file_sha(rank/f'fold-{i}.pt')==digest,'Weights changed')
    replay=read(rank/'replay.json',REPLAY)
    require(replay['frozen']==FROZEN and replay['source']==ranking.INDEX['replay'],'Different ranker')
    reports={}
    for name,rows,(batch,labels) in zip(('dev','replay'),
            (read(rank/'crossfit.json',model['check']),replay['rows']),inputs_and_labels,strict=True):
        known={r['key']:r for r in labels}
        require([r['key'] for r in rows]==[e['key'] for e,_ in batch if e['status']=='ok'],'Missing rank output')
        def count(threshold):
            selected=[r for r in rows if r['score']>=threshold]
            out=dict(signals=len(selected),controls=sum(not known[i['key']]['boxes'] for i in selected))
            for method in ('before','after'):
                hits=[known[i['key']] for i in selected
                      if any(iou(i[method],b)>=.5 for b in known[i['key']]['boxes'])]
                out[method]=dict(frames=len(hits),groups=len({x['group'] for x in hits}))
            return out
        reports[name]=dict(accepted=count(model['threshold']),zero_logit=count(0),
                           forced=count(-np.inf),threshold=model['threshold'])
    return reports


def audit(dest):
    sets=[load_pairs(dest/part) for part in ('dev','replay')]
    check_split(sets)
    reports={part:paired_audit(dest/part,*data) for part,data in zip(('dev','replay'),sets,strict=True)}
    reports['rank']=check_model(dest,sets)
    lock(dest/'ceilings.json',reports)
    return reports


def series_rows(root,dest,part):
    folder=dest/'series'/part
    _,frames=series.scan.frames(root,part,series.UNSEEN)
    spec=series.specification(frames)
    require(read(folder/'plan.json')==spec,'Different sequence or recipe')
    observed=series.scan.read_packet(folder/'observed.json',fingerprint(serialize(spec)))
    previous,_=reference.judge(root,root/'首烟动态定位',part,CLOCK if part=='unseen' else None)
    geometry=part not in ('unseen','clear','watch')
    result=[]
    for r,item in zip(previous,observed,strict=True):
        require(all(r[k]==item[k] for k in ('key','refs','status')),'Different exposure or prior frames')
        base=r['dual'] if geometry else r['original']
        signals={k:base or box for k,box in series.policy(item).items()}
        result.append(dict(r,base=base,lens=item,**signals))
    return result


def overview(rows):
    output={}
    for key in POLICIES:
        data=assess(rows,key)
        localized=[r for r in rows if r[key] and 0<=r['seconds']<=60 and
                   any(centered(t,r[key]) for t in r['truth'])]
        data['inside']=len({r['group'] for r in localized})
        data['inside_frames']=len(localized)
        output[key]=data
    return output


def evaluate(root,dest,parts):
    scores={}
    historical=[]
    for part in parts:
        rows=series_rows(root,dest,part)
        if part in ('clear','watch'):
            report={k:dict(frames=sum(bool(r[k]) for r in rows),spans=len(reference.measure.focus.spans(rows,k)))
                    for k in POLICIES}
        elif part=='unseen':
            report={k:reference.measure.timed(rows,k) for k in POLICIES}
        else:
            historical.extend(rows)
            report=overview(rows)
        counts=Counter(r['status'] for r in rows)
        counts.update(second_pass=sum(r['lens']['fine'] is not None for r in rows))
        scores[part]=dict(report=report,counts=dict(counts))
        lock(dest/'series'/part/'evaluation.json',dict(report=report,counts=dict(counts),
                 inputs=file_sha(dest/'series'/part/'observed.json'),code=file_sha(Path(__file__))))
    if historical:
        scores['pooled']=overview(historical)
    if set(parts)==set(series.PARTS):
        lock(dest/'series/results.json',scores)
    return scores


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('dest',type=Path)
    p.add_argument('--parts',nargs='+',choices=series.PARTS)
    opts=p.parse_args()
    if opts.parts:
        results=evaluate(opts.root,opts.dest,opts.parts)
        for name,item in results.get('pooled',{}).items():
            print(name,{k:item[k] for k in ('early_hit','hit','prior','inside','first_without_prior')})
    else:
        results=audit(opts.dest)
        print(results['replay']['dual'],results['rank']['replay']['accepted'])
