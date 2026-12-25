"""Opened stills only. Report location and workload separately for camera and gateway encodings."""
from argparse import ArgumentParser
from collections import defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from generic_agents.smoke_sequence import _aligned, _box, _unit
from scripts import fire_rtdetr_private as rt
from scripts.fire_blind_infer import check, digest, freeze

SWAP = '1561db841579f31279a922366ad18916369035e27e81bfe0112668c627afab1b'
EARLY = '7910511e9ab89237c063fce0e1da3962cce152ef543d2a56151e5aaee10dfadd'
CAMERA = ('primary','dual','plain','swap','rt_default','rt_comparison','corroborated')
GATEWAY = ('primary','rt_default','rt_comparison')


def decisions(head,primary,supplement=None):
    score,box = head['score'],head['box']
    check(_unit(score) and _box(box),'Invalid detector')
    result = dict(primary=primary,**{'rt_'+k:box if score>=t else None for k,t in rt.POLICIES.items()})
    if supplement is not None:
        dual = supplement['dual']
        extra = supplement['swap']
        check(all(not supplement[k] or _box(supplement[k]) for k in ('dual','plain','swap')))
        check(not dual or (supplement['plain']==extra==dual),'Existing review lost')
        check(not primary or primary==dual,'Existing alarm lost')
        # Exploratory check of location only. A low-scoring RT-DETR box cannot create a cue.
        supported = extra and _aligned(box,extra,.25) and (box[2]-box[0])*(box[3]-box[1])<.15
        result.update(dual=dual,plain=supplement['plain'],swap=extra,
                      corroborated=dual or (extra if supported else None))
    return result


def load(root,out,receipt,early_receipt=EARLY):
    from scripts import fire_auxiliary_score as archive, fire_area_match_score as gateway
    folder = out/'rt'
    index = json.loads(rt.verified(folder/'index.json',receipt))
    plan = json.loads(rt.verified(folder/'plan.json',index['plan']))
    inputs = rt.inputs(root)
    check(plan['code']==sha256(Path(rt.__file__).read_bytes()).hexdigest() and plan['model']==rt.MODEL
          and plan['engine']==rt.RUNTIME and plan['config']==rt.CONFIG and plan['policies']==rt.POLICIES
          and plan['source']==rt.ORIGIN and plan['population']==digest(inputs)
          and len(index['images'])==plan['n']==len(inputs)==5229 and plan['acceptance'] is False)
    early = json.loads(rt.verified(folder/'early.json',early_receipt))
    check(early['plan']==index['plan'] and len(early['images'])==98 and
          early['images']=={s:index['images'][s] for _,s,_,_ in inputs[:98]},'Early outputs were replaced')
    swapped = json.loads(rt.verified(out/'swap/predictions.json',SWAP))
    lookup = {(p,r['key']):r for p,rows in swapped['streams'].items() for r in rows}
    events,days = archive.join(root)
    original = {r['key']:r for r in events+[r for r in days if r['part'] in ('watch','clear')]}
    check(len(lookup)==len(original)==4767)
    frames,_,first,_ = gateway.load(root)
    collections = defaultdict(list)
    for key,photo,path,kind in inputs:
        rt.verified(root/path,photo)
        blob = json.loads(rt.verified(folder/'rows'/(photo+'.json'),index['images'][photo]))
        info = blob['info']
        check(digest(info)==blob['checksum'] and info['plan']==index['plan']
              and (info['key'],info['image'],info['stream'])==(key,photo,kind)
              and isfinite(info['ms']) and info['ms']>0,'Unbound checkpoint')
        head = info['heads']['smoke']
        if kind=='original':
            r = original[key]
            old = lookup[r['part'],key]
            check(old['stamp']==r['stamp'] and old['group']==r['group'],'Incorrect pairing')
            choices = decisions(head,r['base'] if r['alarm'] else None,old)
            record = dict(part=r['part'],group=r['group'],stamp=r['stamp'],t=r.get('t'),
                          truth=r.get('truth',[]),kind=r.get('kind','watchday'))
        else:
            h = frames[key]
            r = original.get(key)
            if r:
                check((h['group'],h['stamp'],h['boxes'])==(r['group'],r['stamp'],r['truth']))
            choices = decisions(head,first[key][0]['box'] if first[key] else None)
            record = dict(part=r['part'] if r else 'unpaired',group=h['group'],stamp=h['stamp'],
                          t=r['t'] if r else None,truth=h['boxes'],kind='marked')
        collections[kind].append(dict(**record,choices=choices,key=key,sha=photo,ms=info['ms'],rt=head))
    return collections


def early(row):
    return row['t'] is not None and 0<=row['t']<=60


def hit(row,method):
    box = row['choices'][method]
    return bool(box and any(_aligned(box,y,.5) for y in row['truth']))


def groups(rows):
    buckets = defaultdict(list)
    for r in rows:
        buckets[r['part'],r['group']].append(r)
    for batch in buckets.values():
        batch.sort(key=lambda r:r['stamp'])
        check(all(a['stamp']<b['stamp'] for a,b in zip(batch,batch[1:])))
    return buckets


def measures(rows,method,*,full_clock):
    part = [r for r in rows if r['kind']!='watchday']
    marked = [r for r in part if r['truth']]
    minute = [r for r in marked if early(r)]
    def signaled(r):
        return bool(r['choices'][method])
    def located(r):
        return hit(r,method)
    def n(items,rule):
        return len({(r['part'],r['group']) for r in items if rule(r)})
    data = dict(located_frames=sum(map(located,marked)),marked_responses=sum(map(signaled,marked)),
                located_groups=n(marked,located),early_frames=sum(map(located,minute)),
                early_response_groups=n(minute,signaled),early_located=n(minute,located),
                early_before_60=n(minute,lambda r:r['t']<60 and located(r)))
    if not full_clock:
        return data
    prompts = [next(r for r in batch if signaled(r)) for batch in groups(part).values() if any(map(signaled,batch))]
    pre = [r for r in part if r['kind']=='pre_onset']
    daily = [r for r in rows if r['kind']=='watchday' and signaled(r)]
    runs = sum(1+sum(b['stamp']-a['stamp']>300 for a,b in zip(batch,batch[1:]))
               for batch in groups(daily).values())
    return dict(**data,pre_frames=sum(map(signaled,pre)),pre_groups=n(pre,signaled),
                day_frames=len(daily),day_runs=runs,
                unmarked_first_minute=sum(early(r) and not r['truth'] and signaled(r) for r in part),
                first_prompt_correct=sum(early(r) and located(r) for r in prompts),
                first_prompt_under_60=sum(early(r) and r['t']<60 and located(r) for r in prompts))


def audit(streams):
    original = streams['original']
    early_raw = {r['key']:r for r in original if early(r) and r['truth']}
    early_gate = {r['key']:r for r in streams['gateway'] if early(r) and r['truth']}
    check(len(early_raw)==49 and early_raw.keys()==early_gate.keys())
    cases = []
    for _,batch in sorted(groups(early_raw.values()).items()):
        notes = []
        for r in batch:
            gateway = early_gate[r['key']]
            notes.append(dict(key=r['key'],t=r['t'],gateway=gateway['sha'],truth=r['truth'],
                              raw_hits=[k for k in CAMERA if hit(r,k)],
                              gateway_hits=[k for k in GATEWAY if hit(gateway,k)],
                              rt_raw=r['rt'],rt_gateway=gateway['rt']))
        cases.append(dict(no_zero=not any(r['t']==0 for r in batch),
                          no_raw_alarm=not any(r['choices']['primary'] for r in batch),frames=notes))
    check(len(cases)==28)
    stats = {}
    for k,rows in streams.items():
        timings = sorted(r['ms'] for r in rows)
        stats[k] = dict(ms_median=timings[len(timings)//2],ms_p95=timings[(95*len(timings)-1)//100],
                        n=len(rows),marked=sum(bool(r['truth']) for r in rows),
                        early_high=max(r['rt']['score'] for r in rows if early(r) and r['truth']),
                        policies={m:measures(rows,m,full_clock=k=='original')
                                  for m in (CAMERA if k=='original' else GATEWAY)})
    return dict(stats=stats,early_total=len(groups([r for r in original if early(r)])),
                early_marked=len(cases),missing_marked_zero=sum(c['no_zero'] for c in cases),
                no_primary_among_marked=sum(c['no_raw_alarm'] for c in cases),cases=cases)


def score(root,out,receipt,early_receipt=EARLY):
    streams = load(root.resolve(),out,receipt,early_receipt)
    report = audit(streams)
    value = dict(code=sha256(Path(__file__).read_bytes()).hexdigest(),acceptance=False,training=False,
                 field_evidence=False,replay=receipt,early=early_receipt,swap=SWAP,**report)
    return freeze(out/'rt/comparison.json',value)


if __name__=='__main__':
    parser = ArgumentParser(description=__doc__)
    for name in ('root','out'):
        parser.add_argument(name,type=Path)
    parser.add_argument('receipt')
    parser.add_argument('--early',default=EARLY,help='First 98 image receipt printed by the matching inference run')
    args = parser.parse_args()
    print(score(args.root,args.out,args.receipt,args.early))
