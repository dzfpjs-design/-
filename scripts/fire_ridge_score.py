"""Seal predictions before reading scoring labels. Report missed windows and review burden."""
import argparse
from io import BytesIO
import json
from pathlib import Path
from time import monotonic

import numpy as np
import torch

from generic_agents.fire_watch_focus import compact
from scripts.fire_bench import checksum,PRIMARY,SECONDARY
from scripts.fire_codec_baseline import load
from scripts.fire_codec_train import earliest
from scripts.fire_feature_maps import checked,seal
from scripts.fire_fine_data import manifest
from scripts.fire_prior_cues import require
from scripts.fire_ridge_fit import ARMS
from scripts.fire_ridge_model import PatchNet,load_views,matched,predict
from scripts.fire_ridge_proposals import INDEX,DAYS,BASE
from scripts.fire_ridge_views import intersection


def network(dest,selection,arm,device):
    chosen = json.loads(checked(dest/'fit/selection.json',selection))[arm]
    protocol = json.loads(checked(dest/'fit/recipe.json',chosen['recipe']))
    require(chosen['name']==arm and arm in ARMS)
    for key in ('fire_ridge_model.py','fire_ridge_fit.py'):
        require(checksum(Path(__file__).with_name(key).read_bytes())==protocol['scripts'][key])
    weight = checked(dest/'fit'/arm/(chosen['sha']+'.pt'),chosen['sha'])
    state = torch.load(BytesIO(weight),map_location='cpu',weights_only=True)
    net = PatchNet(arm=='temporal')
    net.load_state_dict(state['net'])
    return net.to(device).eval(),chosen['threshold']


def forecast(root,encoded,dest,selection,pins,device):
    torch.set_num_threads(5)
    start = monotonic()
    outputs = {}
    for part,(_,items) in load(root,encoded,INDEX,DAYS).items():
        views = load_views(dest,part,pins[part],len(items))
        output = [dict(watch=row['watch']) for row in items]
        for arm in ARMS:
            net,threshold = network(dest,selection,arm,device)
            pred = predict(net,views,device,arm=='temporal')
            for record,p in zip(output,pred,strict=True):
                record[arm] = p
            print(part,arm,round(monotonic()-start,1),flush=True)
        outputs[part] = output
        del views
    return seal(dest/('scores-'+device+'.json'),dict(scores=outputs,selection=selection,device=device,
                index=INDEX,days=DAYS,pins=pins,script=checksum(Path(__file__).read_bytes())))


def decisions(base,pred,limits):
    require(base['watch']==pred['watch'])
    result = dict(watch=base['watch'],baseline=base['cue'],alarm=base['alarm'],weak=base['weak'])
    free = base['good'] and not any(base[k] for k in ('cue','alarm','follow'))
    for arm,threshold in limits.items():
        p = pred[arm]
        cue = compact(p['box']) if free and p and p['score']>threshold else None
        result[arm] = dict(peak=p['box'] if p else None,before=p['before'] if p else None,
                           extra=cue,combined=base['cue'] or cue)
    return result


def compare(rows):
    def stats(boxes):
        hits = [r for r,b in zip(rows,boxes,strict=True) if matched(b,r['box'])>=.50]
        return dict(marked=sum(bool(b) for b in boxes),matched=len(hits),groups=len({r['group'] for r in hits}),
                    dates=len({r['event'] for r in hits}))
    result = dict(frames=len(rows),groups=len({r['group'] for r in rows}),dates=len({r['event'] for r in rows}),
                  current=stats([r['baseline'] for r in rows]))
    for arm in ARMS:
        result[arm] = {key:stats([r[arm][key] for r in rows]) for key in ('peak','before','extra','combined')}
    return result


def workload(rows):
    def episodes(arm):
        chosen = [r for r in rows if r[arm]['extra']]
        last,n = {},0
        for row in sorted(chosen,key=lambda r:r['stamp']):
            group = row['group']
            n += int(group not in last or row['stamp']-last[group]>300)
            last[group] = row['stamp']
        return dict(extra=len(chosen),without_weak=sum(not r['weak'] for r in chosen),runs=n)
    return dict(frames=len(rows),base=sum(bool(r['baseline']) for r in rows),
                **{arm:episodes(arm) for arm in ARMS})


def report(root,encoded,dest,pin,device):
    pred = json.loads(checked(dest/('scores-'+device+'.json'),pin))
    require(pred['index']==INDEX and pred['days']==DAYS and pred['device']==device)
    require(pred['script']==checksum(Path(__file__).read_bytes()))
    limits = {k:v['threshold'] for k,v in json.loads(checked(dest/'fit/selection.json',pred['selection'])).items()}
    base = json.loads(checked(encoded/'baseline.json',BASE))
    require(base['models']==[PRIMARY,SECONDARY] and base['index']==INDEX and base['days']==DAYS)
    data = {}
    for part,(_,items) in load(root,encoded,INDEX,DAYS).items():
        data[part] = []
        for original,row,s in zip(items,base['scores'][part],pred['scores'][part],strict=True):
            require(row['watch']==original['watch'] and row['digest']==original['digest'])
            data[part].append(dict(group=original['group'],stamp=original['stamp'],**decisions(row,s,limits)))
    truth = manifest(root/'烟羽专用训练/history','timeline')
    origin = earliest(truth)
    early, annotated, prior, full = [],[],[],[]
    views = load_views(dest,'timeline',pred['pins']['timeline'],len(truth))
    for t,r,(features,_,_) in zip(truth,data['timeline'],views,strict=True):
        require(t['group']==r['group'] and t['stamp']==r['stamp'])
        if t['box_status']=='pre_onset' and t['stamp']<=origin[t['event']]-300:
            prior.append(r)
        if t['box_status']!='annotated' or not t['box']:
            continue
        annotated.append({**r,**t})
        if 0<=t['t']<60:
            early.append(annotated[-1])
            full.append(intersection(features,np.array([t['box']])).max(initial=0))
    result = dict(scores=pin, baseline=BASE, threshold=limits, first=compare(early),
                  available=sum(float(v)>=.5 for v in full),
                  minute=compare([r for r in annotated if 0<=r['t']<=60]),all=compare(annotated),
                  prior=workload(prior),watch=workload(data['days']))
    return seal(dest/('report-'+device+'.json'),result)


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    for p in ('root','encoded','dest'):
        ap.add_argument(p,type=Path)
    ap.add_argument('selection')
    ap.add_argument('timeline')
    ap.add_argument('days')
    ap.add_argument('--device',choices=('mps','cpu'),required=True)
    a = ap.parse_args()
    out = forecast(a.root,a.encoded,a.dest,a.selection,dict(timeline=a.timeline,days=a.days),a.device)
    print('sealed',out,flush=True)
    print('report',report(a.root,a.encoded,a.dest,out,a.device))
