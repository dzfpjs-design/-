"""Freeze the two grid-head outputs before scoring cue localization and review burden."""
import argparse
import json
from pathlib import Path
from time import monotonic

import torch

from generic_agents.fire_watch_focus import compact
from scripts import fire_detector_rank as rank
from scripts.fire_bench import checksum, PRIMARY, SECONDARY
from scripts.fire_codec_train import earliest
from scripts.fire_detector_fields import load
from scripts.fire_feature_maps import checked, seal
from scripts.fire_native_coverage import burden
from scripts.fire_prior_cues import require
from scripts.fire_ridge_model import matched
from scripts.fire_ridge_proposals import BASE, DAYS, INDEX, datasets, source


def forecast(root,encoded,dest,selection,device):
    torch.set_num_threads(4)
    chosen = json.loads(checked(dest/'model/selection.json',selection))
    fields = json.loads(checked(dest/'fields/index.json',rank.LOCK))
    nets = {}
    for arm in rank.ARMS:
        row = chosen[arm]
        recipe = json.loads(checked(dest/'model/recipe.json',row['recipe']))
        require(recipe['input']==rank.LOCK and recipe['source']==checksum(Path(rank.__file__).read_bytes()))
        require(arm==row['arm'])
        pin = row['weights']
        net = rank.CentreNet(arm)
        net.load_state_dict(rank.open_state(dest/'model'/arm/(pin+'.pt'),pin)['net'])
        nets[arm] = net.to(device)
    start = monotonic()
    scores = {}
    for name,(_,items) in datasets(root,encoded).items():
        if name not in ('timeline','days'):
            continue
        features = load(dest/'fields',name,items,fields[name])
        rows = [dict(watch=x['watch'],digest=x['digest']) for x in items]
        for arm,net in nets.items():
            for row,pred in zip(rows,rank.predict(net,features,device),strict=True):
                row[arm] = pred
            print(name,arm,round(monotonic()-start,1),flush=True)
        scores[name] = rows
        del features
    return seal(dest/('scores-'+device+'.json'),dict(scores=scores,selection=selection,device=device,
                fields=rank.LOCK,script=checksum(Path(__file__).read_bytes())))


def decide(base,pred,limits):
    require(pred['watch']==base['watch'] and pred['digest']==base['digest'])
    free = base['good'] and not any(base[k] for k in ('cue','alarm','follow'))
    row = dict(baseline=base['cue'],weak=base['weak'])
    for arm,threshold in limits.items():
        p = pred[arm]
        extra = compact(p['box']) if free and p['score']>threshold else None
        row[arm] = dict(extra=extra,combined=base['cue'] or extra,peak=p['box'])
    return row


def stats(rows):
    def measure(boxes):
        hits = [row for row,box in zip(rows,boxes,strict=True) if matched(box,row['box'])>=.50]
        n = sum(bool(b) for b in boxes)
        return dict(marked=n,matched=len(hits),missed_boxes=n-len(hits),groups=len({r['group'] for r in hits}))
    result = dict(frames=len(rows),groups=len({r['group'] for r in rows}),dates=len({r['event'] for r in rows}),
                  baseline=measure([r['baseline'] for r in rows]))
    for arm in rank.ARMS:
        result[arm] = {k:measure([r[arm][k] for r in rows]) for k in ('peak','extra','combined')}
    return result


def workload(rows):
    return dict(frames=len(rows),**{arm:burden([r for r in rows if r[arm]['extra']]) for arm in rank.ARMS})


def report(root,encoded,dest,pin,device):
    pred = json.loads(checked(dest/('scores-'+device+'.json'),pin))
    require(pred['fields']==rank.LOCK and pred['device']==device)
    require(pred['script']==checksum(Path(__file__).read_bytes()))
    chosen = json.loads(checked(dest/'model/selection.json',pred['selection']))
    limits = {arm:chosen[arm]['threshold'] for arm in rank.ARMS}
    base = json.loads(checked(encoded/'baseline.json',BASE))
    require(base['models']==[PRIMARY,SECONDARY] and base['index']==INDEX and base['days']==DAYS)
    data = {}
    for name,(_,items) in datasets(root,encoded).items():
        if name not in ('timeline','days'):
            continue
        data[name] = []
        for item,row,s in zip(items,base['scores'][name],pred['scores'][name],strict=True):
            require(row['watch']==item['watch'] and row['digest']==item['digest'])
            data[name].append(dict(group=item['group'],stamp=item['stamp'],**decide(row,s,limits)))
    truth = source(root)['timeline']
    origin = earliest(truth)
    prior,annotated = [],[]
    for t,r in zip(truth,data['timeline'],strict=True):
        require(t['group']==r['group'] and t['stamp']==r['stamp'])
        if t['box_status']=='pre_onset' and t['stamp']<=origin[t['event']]-300:
            prior.append(r)
        if t['box_status']=='annotated' and t['box']:
            annotated.append(dict(**r,event=t['event'],box=t['box'],t=t['t']))
    return seal(dest/('report-'+device+'.json'),dict(scores=pin,baseline=BASE,threshold=limits,
        first=stats([r for r in annotated if 0<=r['t']<60]),
        minute=stats([r for r in annotated if 0<=r['t']<=60]),all=stats(annotated),
        prior=workload(prior),watch=workload(data['days'])))


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ('root','encoded','dest'):
        ap.add_argument(key,type=Path)
    ap.add_argument('--device',choices=('mps','cpu'),default='cpu')
    job = ap.add_mutually_exclusive_group(required=True)
    job.add_argument('--selection')
    job.add_argument('--scores')
    args = ap.parse_args()
    fn = forecast if args.selection else report
    print(fn(args.root,args.encoded,args.dest,args.selection or args.scores,args.device))
