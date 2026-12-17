"""Compare identical five-network scoring at calibration and replay using disjoint dates."""
from pathlib import Path
import argparse

import numpy as np
import torch

from scripts import fire_lens_rank as fit, fire_lens_score as judge
from scripts.fire_onset import read, lock, fingerprint, serialize, require
from scripts.fire_onset_rank import iou
from scripts.fire_plume_inputs import file_sha


def dates(rows):
    train=set()
    held=set()
    for r in rows:
        stamp=r['group'][:8]
        (held if fit.fold(stamp)==0 else train).add(stamp)
    require(train and held and not train.intersection(held),'Need disjoint calibration dates')
    return train,held


def threshold(values, known):
    controls=[v['score'] for v in values if not known[v['key']]['boxes']]
    require(controls and np.isfinite(controls).all(),'No finite controls')
    return max(controls)+.0001


def ensemble(directory,checks,packed):
    predictions=[]
    require(len(checks)==fit.FOLDS,'Wrong ensemble size')
    for i,sha in enumerate(checks):
        path=directory/f'member-{i}.pt'
        require(file_sha(path)==sha,'Model provenance changed')
        predictions.append(fit.apply(fit.restore(path),*packed))
    return np.mean(predictions,axis=0)


def plan(device):
    return dict(
        code=[file_sha(Path(z)) for z in (__file__,fit.__file__,fit.src.__file__)],
        dev=fit.src.SEALED['dev'][0], index=fit.INDEX['dev'], held_out=0,
        device=device, seeds=[fit.SEED+1000+i for i in range(fit.FOLDS)],
        reduction='mean logits and offsets before ranking', torch=str(torch.__version__))


def train(root,device):
    dest=root/'calibrated'
    dest.mkdir(exist_ok=True,mode=0o700)
    spec=plan(device)
    lock(dest/'plan.json',spec)
    batch,labels=judge.load_pairs(root/'dev')
    judge.check_split([(batch,labels)])
    lookup={r['key']:r for r in labels}
    train_days,held_days=dates(labels)
    region={r['key']:{*r['refs'],r['key']} for r,_ in batch}
    groups=[set().union(*(region[r['key']] for r in labels if r['group'][:8] in days))
            for days in (train_days,held_days)]
    require(not groups[0].intersection(groups[1]),'History crosses calibration')
    ids,b,a,x=fit.dataset(root/'dev')
    allow=np.array([lookup[k]['group'][:8] in train_days for k in ids])
    target=np.stack([fit.targets(box,lookup[k]['boxes']) if permitted else
                     np.zeros((len(box),5),np.float32)
                     for k,box,permitted in zip(ids,b,allow,strict=True)])
    tensors=fit.stack((x[allow],a[allow],target[allow]),device)
    trained=[]
    for i,seed in enumerate(spec['seeds']):
        path=dest/f'member-{i}.pt'
        record=path.with_suffix('.json')
        if record.exists():
            require(file_sha(path)==read(record)['sha'],'Changed member')
        else:
            model=fit.fit(seed,device,np.ones(int(allow.sum()),bool),b[allow],target[allow],tensors)
            tmp=path.with_suffix('.partial')
            torch.save(model.state_dict(),tmp)
            tmp.replace(path)
            lock(record,dict(sha=file_sha(path)))
        trained.append(file_sha(path))
        print('fitted',i,flush=True)
    keys=[k for k,ok in zip(ids,allow,strict=True) if not ok]
    result=ensemble(dest,trained,fit.stack((x[~allow],a[~allow]),'cpu'))
    scores=fit.propose(b[~allow],result.reshape(len(keys),b.shape[1],5),keys)
    lock(dest/'controls.json',scores)
    cutoff=threshold(scores,lookup)
    control_count=sum(not lookup[k]['boxes'] for k in keys)
    lock(dest/'model.json',dict(plan=fingerprint(serialize(spec)),cutoff=cutoff,files=trained,
            controls=file_sha(dest/'controls.json'),negative_count=control_count,
            train_dates=len(train_days),held_dates=len(held_days)))
    print(len(train_days),len(held_days),len(keys),control_count,cutoff,file_sha(dest/'model.json'))


def predict(root,sha):
    dest=root/'calibrated'
    snapshot=read(dest/'model.json',sha)
    recipe=read(dest/'plan.json',snapshot['plan'])
    require(recipe==plan(recipe['device']),'Different recipe')
    ids,b,a,x=fit.dataset(root/'replay')
    result=ensemble(dest,snapshot['files'],fit.stack((x,a),'cpu'))
    rows=fit.propose(b,result.reshape(len(ids),b.shape[1],5),ids)
    lock(dest/'replay.json',dict(sha=sha,index=fit.INDEX['replay'],rows=rows))
    print(file_sha(dest/'replay.json'))


def score(root,sha):
    dest=root/'calibrated'
    replay=read(dest/'replay.json',sha)
    snapshot=read(dest/'model.json',replay['sha'])
    sets=[judge.load_pairs(root/name) for name in ('dev','replay')]
    judge.check_split(sets)
    train,held=dates(sets[0][1])
    lookup={r['key']:r for r in sets[0][1]}
    validation=read(dest/'controls.json',snapshot['controls'])
    require(all(lookup[r['key']]['group'][:8] in held for r in validation)
            and threshold(validation,lookup)==snapshot['cutoff'],'Changed control set')
    previous={r['site'] for r in lookup.values()}
    records=replay['rows']
    require([r['key'] for r in records]==[b['key'] for b,_ in sets[1][0] if b['status']=='ok'],
            'Eligible frame omitted')
    indexed={r['key']:r for r in records}
    def count(labels):
        positive=[l for l in labels if l['boxes']]
        fired=[l for l in labels if l['key'] in indexed and indexed[l['key']]['score']>=snapshot['cutoff']]
        matched=[l for l in fired if any(iou(indexed[l['key']]['after'],b)>=.5 for b in l['boxes'])]
        return dict(positive=len(positive),groups=len({l['group'] for l in positive}),
                    controls=len(labels)-len(positive),control_prompts=sum(not l['boxes'] for l in fired),
                    positive_prompts=sum(bool(l['boxes']) for l in fired),hits=len(matched),
                    hit_groups=len({l['group'] for l in matched}))
    rows=sets[1][1]
    summary=dict(all=count(rows),new_sites=count([r for r in rows if r['site'] not in previous]))
    lock(dest/'report.json',dict(source=sha,summary=summary))
    print(summary)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('dest',type=Path)
    p.add_argument('--device',default='mps',choices=['cpu','mps'])
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--predict')
    mode.add_argument('--score')
    args=p.parse_args()
    torch.set_num_threads(4)
    if args.predict:
        predict(args.dest,args.predict)
    elif args.score:
        score(args.dest,args.score)
    else:
        train(args.dest,args.device)
