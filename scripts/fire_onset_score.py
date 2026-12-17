"""Compare locked temporal re-ranking to earlier monitors, without modifying their decisions."""
from collections import Counter
from pathlib import Path
import argparse
import os

from scripts.fire_onset import FILES, fingerprint, lock, read, require, serialize
from scripts.fire_onset_rank import iou, seal


PINS = dict(old='2a43f35cf1dbfe453c119562d581646eeed46d790d9aa84b1579fd498de5ea35',
            base='9745f505672c30080dbe2866d6e0afaba05ca8e7d3bee75dbca3d1b18bfaa28d',
            fine='da2255ee73bf02a31000c77f46f837154673f9eafdf619e8d8622bfc0637e1a6')


def material(history,work):
    plan=read(work/'plan.json')
    seal(work,plan['model'])
    a=read(work/'forecast.json')
    require(a['checksum']==fingerprint(serialize(a['rows']))
            and a['plan']==fingerprint(serialize(plan)),'Changed forecast')
    base=read(history/'test.baseline.json',PINS['base'])
    old=read(history/'test.forecast.json',PINS['old'])['outputs']
    fine=read(history.parent/'fine1'/'timeline.json',PINS['fine'])
    cases=read(history/'timeline.json',FILES['timeline'])
    maps=[{p['key']:p for p in data} for data in [base,old,fine['outputs'],a['rows']]]
    require(all(len(m)==len(cases) for m in maps),'Incomplete method')
    for r in cases:
        key=r['digest']
        b,o,f,c=[m.pop(key) for m in maps]
        require(all(p['stamp']==r['stamp'] and p['group']==r['group'] for p in (b,o,f,c)),
                'Inconsistent cameras')
        require(c['extra']==(c['box'] if c['score']>plan['model']['cutoff'] else None),
                'Decision mismatch')
        accepted=f['choice'] and f['choice']['score']>fine['limit']
        r.update(state=c['state'],dual=b['dual'],old=b['dual'] or o['extra'],
                 fine=b['dual'] or (f['choice']['box'] if accepted else None),
                 onset=c['extra'],combined=b['dual'] or c['extra'])
    return cases


def metrics(rows,method):
    def count(items):
        return len({x['group'] for x in items})
    pos=[r for r in rows if r['box_status']=='annotated']
    negative=[r for r in rows if r['box_status']=='pre_onset']
    require(all(r['t']>=0 and r['box'] for r in pos) and
            all(r['t']<0 and not r['box'] for r in negative),'Ambiguous chronology')
    def early(items):
        return [r for r in items if 0<=r['t']<=60]
    hit=[r for r in pos if iou(r[method],r['box'])>=.5]
    wrong=[r for r in pos if r[method] and iou(r[method],r['box'])<.5]
    noise=[r for r in negative if r[method]]
    before=[r for r in negative if r[method] and not r['dual']]
    return dict(total_views=count(pos),first_views=count(early(pos)),found=count(hit),
                found_frames=len(hit),first=count(early(hit)),first_frames=len(early(hit)),
                early_wrong_boxes=len(early(wrong)),mismatches=len(wrong),
                prior=len(noise),prior_views=count(noise),added_prior=len(before))


def score(history,work):
    cases=material(history,work)
    methods={k:metrics(cases,k) for k in ('dual','old','fine','onset','combined')}
    support=Counter((r['state'],r['box_status']) for r in cases)
    for method,stats in methods.items():
        print(method,*[stats[k] for k in ('first','first_frames','early_wrong_boxes','found',
                                         'found_frames','mismatches','prior','prior_views','added_prior')])
    report=dict(methods=methods,support=[list(k)+[v] for k,v in sorted(support.items())],
                forecast=read(work/'forecast.json')['checksum'])
    lock(work/'results.json',report)
    ready=[r for r in cases if r['state']=='ready']
    common=dict(forecast=report['forecast'],methods={k:metrics(ready,k) for k in methods})
    common['first']={k:[dict(group=r['group'],stamp=r['stamp'],t=r['t']) for r in cases
        if r['box_status']=='annotated' and 0<=r['t']<=60 and iou(r[k],r['box'])>=.5]
        for k in methods}
    lock(work/'support.json',common)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history',type=Path)
    parser.add_argument('work',type=Path)
    score(**vars(parser.parse_args()))
