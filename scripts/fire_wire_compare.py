"""Replay camera timing without access to labels, model training or live alarms."""
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

from generic_agents.smoke_detector import _broad
from generic_agents.smoke_sequence import _aligned, _box
from scripts.fire_alert_video import checked,save
from scripts.fire_clock_probe import save_receipt
from scripts.fire_wire_probe import source

POLICY = dict(peak=.5,weak=.2,iou=.30,period_ms=250,batch=5,edge=640)


def offsets(clock,scale):
    """One start for each source frame in the initial sampling period."""
    step=Fraction(POLICY['period_ms'],1000)
    scale=Fraction(scale)
    if not clock or scale<=0 or any(type(x) is not int for x in clock) or any(
            b<=a for a,b in zip(clock,clock[1:])):
        raise ValueError('Invalid PTS')
    minimum=step/scale
    for first,t in enumerate(clock):
        if t-clock[0]>=minimum:
            break
        selected=[first]
        for i in range(first+1,len(clock)):
            if clock[i]-clock[selected[-1]]>=minimum:
                selected.append(i)
        yield selected


def candidate(batch):
    """The main camera alarm always wins. Rescore at most one image per batch."""
    if not 1<=len(batch)<=POLICY['batch']:
        raise ValueError('Invalid batch')
    if any(v['primary']>=POLICY['peak'] for v in batch):
        return None
    choices=[]
    for v in batch:
        primary=_box(v['box'])
        secondary=_box(v['secondary_box'])
        if v['primary']>=POLICY['weak'] and primary:
            choices.append((v['primary'],v['frame'],primary))
        if v['secondary']>=POLICY['peak'] and secondary and not _broad(secondary):
            choices.append((v['secondary'],v['frame'],secondary))
    if choices:
        _,index,box=max(choices)
        return index,box


def schedules(rows,clock,scale):
    for phase,seq in enumerate(offsets(clock,scale)):
        for start in range(POLICY['batch']):
            # First partial group models where a pre-existing batch ends.
            cuts=[0]+list(range(start or POLICY['batch'],len(seq),POLICY['batch']))+[len(seq)]
            groups=[seq[a:b] for a,b in zip(cuts,cuts[1:])]
            calls=[x for group in groups if (x:=candidate([rows[i] for i in group]))]
            yield phase,start,seq,groups,calls


def assess(rows,clock,scale,extra):
    runs=[]
    for phase,start,seq,groups,calls in schedules(rows,clock,scale):
        high=[i for i in seq if rows[i]['primary']>=POLICY['peak']]
        agree=[]
        for i,anchor in calls:
            item=extra[i]
            box=_box(item['box'])
            if (item['primary']>=POLICY['peak'] and box and not _broad(box)
                    and _aligned(box,anchor,POLICY['iou'])):
                agree.append(i)
        runs.append(dict(phase=phase,head=start,samples=len(seq),batches=len(groups),
                         alarm_groups=sum(any(i in high for i in g) for g in groups),
                         calls=len(calls),hits=len(high),first=min(high,default=None),
                         review=len(agree),additional=min(agree,default=None)))
    return runs


def init():
    from scripts import fire_lens_detect as lens
    from generic_agents.fire_compute import load_detector
    lens.pair=load_detector(os.environ['GA_SMOKE_PROVIDER'])


def extra_scores(folder,rows,indices,pin):
    from generic_agents.smoke_detector import _decode
    from scripts.fire_clip_probe import response
    extra={}
    for start in range(0,len(indices),100):
        block=indices[start:start+100]
        path=folder/f'pass-{start:05}.json'
        receipt=path.with_suffix('.sha')
        if receipt.exists():
            saved=json.loads(checked(path,receipt.read_text()))
            if (saved['plan']!=pin or [v['frame'] for v in saved['rows']]!=block or
                    any(row['jpeg']!=rows[row['frame']]['jpeg'] for row in saved['rows'])):
                raise ValueError('Different checkpoint')
            batch=saved['rows']
        else:
            batch=[]
            for i in block:
                data=checked(folder/f'{i:06}.jpg',rows[i]['jpeg'])
                begin=time.monotonic()
                score,box=response(_decode(data))
                batch.append(dict(frame=i,jpeg=rows[i]['jpeg'],primary=score,box=box,
                                  elapsed_ms=round(1000*(time.monotonic()-begin),3)))
            save_receipt(receipt,save(path,dict(plan=pin,rows=batch)))
        extra.update((r['frame'],r) for r in batch)
    return extra


def assess_file(job):
    root,folder,key,digest=job
    name,variant=key.split('/')
    if variant not in ('source','relay') or not name.isalnum():
        raise ValueError('Invalid archive key')
    entry,_,clock=source(root,name)
    target=folder/key
    record=json.loads(checked(target/'result.json',digest))
    plan=json.loads(checked(target/'plan.json',record['plan']))
    from scripts.fire_bench import PRIMARY,SECONDARY
    if (record['key']!=entry['sha256'] or plan['provider']!=os.environ['GA_SMOKE_PROVIDER']
            or (plan['primary'],plan['secondary'])!=(PRIMARY,SECONDARY)):
        raise ValueError('Wrong source or model')
    rows=record['rows']
    if len(rows)!=len(clock) or any(v['frame']!=i or v['pts']!=clock[i] or
            not 0<=v['primary']<=1 or not 0<=v['secondary']<=1 for i,v in enumerate(rows)):
        raise ValueError('Invalid ledger')
    scale=entry['time_base']
    candidates=sorted({i for *_,calls in schedules(rows,clock,scale) for i,_ in calls})
    pin=save(target/'policy.json',dict(policy=POLICY,source=digest))
    extra=extra_scores(target,rows,candidates,pin)
    runs=assess(rows,clock,scale,extra)
    result=dict(policy=pin,frames=len(rows),rates=runs,time_base=scale,
                hits=[r['frame'] for r in rows if r['primary']>=POLICY['peak']],
                extra=save(target/'second.json',list(extra.values())))
    print(key,len(runs),sum(bool(r['hits']) for r in runs),sum(bool(r['hits'] or r['review']) for r in runs),
          len(extra),flush=True)
    return key,save(target/'measured.json',result)


def run(root,folder,locks):
    source_hashes={}
    for lock in locks:
        path=folder/lock
        if path.parent!=folder or not path.name.startswith('lock-'):
            raise ValueError('Invalid lock')
        items=json.loads(path.read_bytes())
        if set(source_hashes)&items.keys():
            raise ValueError('Repeated input')
        source_hashes.update(items)
    if not source_hashes or any(k.rsplit('/',1)[0]+'/'+v not in source_hashes
            for k in source_hashes for v in ('source','relay')):
        raise ValueError('Missing variant')
    frozen=sha256(json.dumps(source_hashes,sort_keys=True).encode()).hexdigest()
    pin=save(folder/('compare-'+frozen[:12]+'.json'),dict(rule=POLICY,inputs=source_hashes))
    with ProcessPoolExecutor(max_workers=3,initializer=init) as pool:
        receipts=dict(pool.map(assess_file,[(root,folder,k,h) for k,h in source_hashes.items()]))
    save(folder/('measured-'+pin[:12]+'.json'),dict(plan=pin,results=receipts))


if __name__=='__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),sys.argv[3:])
