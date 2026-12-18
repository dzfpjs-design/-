"""Apply the locked peak reviewers on every exposure, before joining any outcome labels."""
import argparse
from collections import Counter
import os
from pathlib import Path

import numpy as np
import torch
from scripts import fire_peak_train as train, fire_motion_verify as historical
from scripts.fire_peak_train import peaks, read, require, serialize, fingerprint
from scripts.fire_motion_verify import report

SELECTED = 'cc6c45cdd926d12a7e03acb43555f681126afd8c67b8870df69fb5fe59b2e9ec'
EXPOSURES = '86505a04d54bf42ec3a5b9b56a38469fbd12a54b3d6ca54822af345808ab44fc'
METHODS = ('base',*train.SCORING)


def frozen(root,device):
    torch.set_num_threads(2)
    peaks.clips.init()
    directory = root/peaks.HOME/train.FOLDER
    selected = read(directory/'selected.json',SELECTED)
    require(read(directory/'recipe.json',selected['plan'])==train.plan(root,'mps'),'Training recipe mismatch')
    models = {}
    for method,r in selected['models'].items():
        require(method==r['method'] and method in train.SCORING,'Unexpected ranker')
        if r['epoch'] in models:
            continue
        ckpt = peaks.fit.restore(directory/(str(r['epoch'])+'.pt'),r['weights'])
        require(ckpt['epoch']==r['epoch'] and ckpt['plan']==selected['plan'],'Weights mismatch')
        model = train.Review()
        model.load_state_dict(ckpt['weights'])
        models[r['epoch']] = model.eval().to(device)
    return selected['models'],models


def run_batch(items,chips,policy,models,device):
    live = [i for i,r in enumerate(items) if r['peaks']]
    output = [dict(key=r['key'],state=r['state'],decisions={}) for r in items]
    if not live:
        require(not chips,'Unexpected inputs')
        return output
    batch = np.stack(chips)
    require(len(live)==len(batch),'Missing candidates')
    values = {k:train.predict(model,batch,device) for k,model in models.items()}
    for method,cfg in policy.items():
        for i,logits in zip(live,values[cfg['epoch']],strict=True):
            winner = train.choose(items[i],logits,method)
            winner['send'] = winner['score']>cfg['cutoff']
            winner['adjusted'] = train.adjust(winner['box'],cfg['scale'])
            output[i]['decisions'][method]=winner
    return output


def decisions(root,device):
    policy,models = frozen(root,device)
    dev = peaks.fit.identities(sum([peaks.clips.read(root,k)[0] for k in peaks.DEV],[]))
    base = root/peaks.HOME
    sha = peaks.clips.source.file_sha
    manifest = {k:sha(base/k/'index.json') for k in peaks.replay.PARTS}
    require(fingerprint(serialize(manifest))==EXPOSURES,'Changed input set')
    recipe = dict(policy=SELECTED,input=EXPOSURES,device=device,code=sha(Path(__file__)))
    home = base/'scores'
    stamp = peaks.clips.maps.seal(home/'plan.json',recipe)
    result = {}
    known = set()
    for part in peaks.replay.PARTS:
        rows,items = peaks.cached(root,part)
        ids = peaks.fit.identities(rows)
        peaks.replay.disjoint(dev,ids)
        require(not ids[1]&known,'Duplicated test photo')
        known |= ids[1]
        path = home/(part+'.json')
        if not path.exists():
            scored = []
            for start in range(0,len(items),120):
                group = items[start:start+120]
                chips = [peaks.decode(base/part,r) for r in group if r['peaks']]
                scored.extend(run_batch(group,chips,policy,models,device))
            peaks.clips.maps.seal(path,dict(plan=stamp,rows=scored))
        saved = read(path)
        require(saved['plan']==stamp,'Stale scores')
        for r,item in zip(saved['rows'],items,strict=True):
            require(r['key']==item['key'] and r['state']==item['state'] and
                    set(r['decisions'])==(set(policy) if item['peaks'] else set()),'Misaligned scores')
        result[part] = sha(path)
        print('scored',part,len(items),flush=True)
    return peaks.clips.maps.seal(home/'index.json',result)


def report_signal(row,method,resize=True):
    if row['base']:
        return row['base']
    v = row['decisions'].get(method)
    return v['adjusted' if resize else 'box'] if v and v['send'] else None


def episodes(rows,method):
    items = [dict(r,reported=report_signal(r,method)) for r in rows]
    intervals = report.archive.episodes(items)
    return dict(total=len(items),frames=sum(bool(r['reported']) for r in items),intervals=len(intervals),
                added=sum(not e['had_base'] for e in intervals))


def summarize(rows,method):
    items = [dict(r,reported=report_signal(r,method)) for r in rows]
    comparison = report.archive.assess(items)
    unscaled = report.archive.assess([dict(r,reported=report_signal(r,method,False)) for r in rows])
    early = [r for r in items if r['truth'] and 0<=r['seconds']<=60]
    fired = [r for r in early if r['reported']]
    def center(r):
        return any(train.inside(r['reported'],t) for t in r['truth'])
    alerted = {r['group'] for r in fired}
    centered = {r['group'] for r in fired if center(r)}
    before = set(comparison['prior_groups'])
    strict = {r['group'] for r in fired if r['seconds']<60 and center(r)}-before
    return dict(early_views=comparison['early_views'],fired=len(alerted),center=len(centered),
        center_early_clean=len(strict),unscaled=unscaled['early_hits'],localized=comparison['early_hits'],
        localized_early_clean=sum(v<60 and g not in before for g,v in comparison['early_seconds'].items()),
        all_views=comparison['views'],full=comparison['hits'],pre=comparison['prior'],
        prior_groups=len(before),pre_frames=comparison['pre'],early_center=sorted(centered),
        early_localization=comparison['early_seconds'])


def audit(root,signature):
    folder = root/peaks.HOME/'scores'
    pins = read(folder/'index.json',signature)
    reports = read(root/'时序特征定位/audit.json',report.photos.AUDIT)['rows']
    older = read(root/'季节值守/对照汇总.json',report.dense.PROOF)
    original = read(root/peaks.clips.HOME/'summary.json',historical.BASE)
    require(original==report.audit(root,historical.PREDICTIONS),'Mismatch in original evaluation')
    methods = {m:{} for m in METHODS}
    combined,days,coverage = [],[],Counter()
    for part in peaks.replay.PARTS:
        images,_ = peaks.clips.read(root,part)
        scores = read(folder/(part+'.json'),pins[part])['rows']
        if part in peaks.clips.maps.SOURCES:
            old = [x for x in reports if x['part']==part]
        elif part=='reserved':
            old = read(root/peaks.clips.HOME/'reference/predictions.json',report.REFERENCE)['rows']
        else:
            f = '固定机位/双模型/'+part+'.json'
            old = read(root/'季节值守'/f,older['sources'][f])['rows']
        trial = []
        for raw,tile,r in zip(images,scores,old,strict=True):
            require(raw['digest']==tile['key']==r['key'],'Mismatched source')
            trial.append(dict(r,**tile,stamp=raw['stamp'],group=raw['group']))
            coverage[tile['state']]+=1
        if part in peaks.clips.maps.SOURCES:
            combined.extend(trial)
            if part in ('clear','watch'):
                days.extend(trial)
        else:
            days.extend(trial)
        if part not in peaks.clips.maps.SOURCES or part in ('clear','watch'):
            for method in methods:
                methods[method][part]=episodes(trial,method)
    results = {}
    for m,parts in methods.items():
        results[m]=dict(archive=summarize(combined,m),days=episodes(days,m),per_day=parts)
    for name in ('base','motion'):
        prev=original['archive']['base' if name=='base' else 'joint']
        run=results[name]['archive']
        require(run['unscaled']==prev['early_hits'] and run['pre']==prev['prior'],'Changed reference')
    return dict(scores=signature,coverage=dict(coverage),methods=results)


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('--device',default='mps',choices=('cpu','mps'))
    args = cli.parse_args()
    root=args.root.resolve()
    signature=decisions(root,args.device)
    result=audit(root,signature)
    print('results',peaks.clips.maps.seal(root/peaks.HOME/'verified.json',result))
