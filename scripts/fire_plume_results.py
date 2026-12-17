"""Freeze same-frame camera decisions, then (and only then) join archive labels."""
from collections import Counter, defaultdict
import argparse
from pathlib import Path

from scripts.fire_onset import read, require, lock, serialize, fingerprint
from scripts.fire_onset_score import material
from scripts.fire_onset_rank import iou
from scripts.fire_fine_data import manifest
from scripts.fire_plume_predict import images_only
from scripts.fire_plume_policy import INPUTS, LABELS, stream
from scripts.fire_plume_inputs import file_sha


SPATIAL = ('primary','secondary','third','dual','single','fused','adaptive',
           'dual_single','dual_fused','dual_adaptive')


def comparison(folder, name, rows, spec):
    packet = read(folder/(name+'.json'))
    require(packet['plan']==spec and packet['sha']==fingerprint(serialize(packet['rows'])),
            'Changed comparison')
    require([r['key'] for r in packet['rows']]==[r['digest'] for r in rows], 'Reference rows changed')
    return packet['rows']


def archive_forecast(root, folder):
    src = root/'新增序列/hpwren'
    images = read(src/'inputs.json',INPUTS)
    out = folder/'reference'
    protocol = read(out/'replay.json')
    require(protocol['input']==INPUTS,'Reference data changed')
    spec = fingerprint(serialize(protocol))
    boxes = comparison(out,'detectors',images,spec)
    grid = comparison(out,'grid',images,spec)
    logits = stream(folder/'dense','fresh',images)
    joined = []
    for r,det,other in zip(logits,boxes,grid,strict=True):
        for name in ('primary','secondary','dual','third','temporal','alarm','alert_or_review'):
            r[name] = det[name]
        for name in ('single','fused','adaptive'):
            r['dual_'+name] = det['dual'] or r[name]
        r['grid'] = other['grid']
        r['grid_available'] = other['available']
        joined.append(r)
    bundle = dict(sources=spec,policy=file_sha(folder/'dense/policy.json'),
                  records=joined,sha=fingerprint(serialize(joined)))
    lock(folder/'decisions.json',bundle)
    return joined


def centered(proposal, truth):
    a,b,c,d = truth
    x,y,u,v = proposal
    return x <= (a+c)/2 <= u and y <= (b+d)/2 <= v


def join(forecast, truth):
    require(len(forecast)==len(truth),'Longer or shorter label stream')
    seen = set()
    output = []
    clocks = {}
    for decision,t in zip(forecast,truth):
        key = decision['key']
        require(key==t['digest'] and key not in seen,'Wrong answer key')
        seen.add(key)
        origin = decision['stamp']-t['t']
        require(clocks.setdefault(decision['group'],origin)==origin,'Onset clock differs')
        kind = t['box_status']
        boxes = t.get('boxes') or ([t['box']] if t.get('box') else [])
        if kind in ('annotated','multiple'):
            require(t['t']>=0 and boxes,'Unmarked positive')
        elif kind=='pre_onset':
            require(t['t']<0 and not boxes,'Conflicting background')
        else:
            require(kind in ('omitted','missing_annotation','excluded','unlabeled','missing'),
                    'Unknown status '+kind)
            boxes = []
        output.append(dict(**decision,event=t['event'],seconds=t['t'],truth=boxes,kind=kind))
    return output


def assess(data, name):
    def views(sub):
        return len({i['group'] for i in sub})
    def early(r):
        return 0<=r['seconds']<=60
    positive = [r for r in data if r['truth']]
    pre = [r for r in data if r['kind']=='pre_onset']
    answered = [r for r in positive if r[name]]
    before = [r for r in pre if r[name]]
    result = dict(early_views=views(filter(early,positive)),views=views(positive),
                  frames=len(positive),early_frames=sum(early(i) for i in positive),
                  response=views(answered),response_early=views(filter(early,answered)),
                  response_frames=len(answered),response_early_frames=sum(early(i) for i in answered),
                  pre=len(pre),prior=len(before),prior_views=views(before),
                  prior_added=sum(not r['dual'] for r in before))
    if name in ('temporal','alarm','alert_or_review'):
        return result
    inside = [r for r in answered if any(centered(r[name],b) for b in r['truth'])]
    result.update(center=views(inside),early_center=views(filter(early,inside)))
    if name=='grid':
        return result
    hit = [r for r in answered if max(iou(r[name],b) for b in r['truth'])>=.5]
    times = {}
    for r in hit:
        times[r['group']] = min(times.get(r['group'],r['seconds']),r['seconds'])
    contaminated = {r['group'] for r in before}
    result.update(hit=views(hit),hit_frames=len(hit),early_hit=views(filter(early,hit)),
        early_hit_frames=sum(early(r) for r in hit),
        first_without_prior=sum(t<=60 and g not in contaminated for g,t in times.items()),
        first_delays=sorted(times.values()))
    return result


def report(rows, methods):
    base = [r for r in rows if r['truth'] or r['kind']=='pre_onset']
    return dict(status=dict(Counter(r['kind'] for r in rows)),
                eligibility=dict(Counter(r['state'] for r in base)),
                metrics={k:assess(rows,k) for k in methods},
                ready={k:assess([r for r in base if r['state']=='ok'],k) for k in methods},
                common={k:assess([r for r in base if r['state']=='ok' and r['reason']!='warming'
                              and r.get('grid_available',True)],k) for k in methods})


def old(root,folder):
    history = root/'烟羽专用训练/history'
    cases = material(history,root/'首烟定位')
    outputs = stream(folder/'dense','timeline',images_only(manifest(history,'timeline')))
    for item,prior in zip(outputs,cases,strict=True):
        require(item['key']==prior['digest'],'Incorrect view')
        item.update(dual=prior['dual'],earlier=prior['combined'])
        for k in ('single','fused','adaptive'):
            item['dual_'+k] = item['dual'] or item[k]
    return join(outputs,cases)


def evaluate(root, folder, which):
    if which=='old':
        rows = old(root,folder)
        methods = ('earlier',*SPATIAL[3:])
    else:
        predictions = archive_forecast(root,folder)
        labels = read(root/'新增序列/hpwren/truth/labels.json',LABELS)
        rows = join(predictions,labels)
        methods = (*SPATIAL,'alarm','alert_or_review','temporal','grid')
    summary = report(rows,methods)
    if which=='fresh':
        earlier = {i['site'] for p in ('train','valid') for i in manifest(root/'烟羽专用训练/history',p)}
        images = read(root/'新增序列/hpwren/inputs.json',INPUTS)
        unseen = {i['group'] for i in images if i['site'] not in earlier}
        summary['new_sites'] = report([r for r in rows if r['group'] in unseen],methods)
    lock(folder/(which+'.json'),summary)
    print(summary['status'])
    for name,s in summary['metrics'].items():
        print(name,*[s.get(k,'-') for k in ('early_views','early_hit','early_center','response_early',
                              'views','hit','hit_frames','prior','pre','prior_views','first_without_prior')])
    return rows


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('which',choices=['old','fresh'])
    cli=parser.parse_args()
    evaluate(cli.root,cli.folder,cli.which)
