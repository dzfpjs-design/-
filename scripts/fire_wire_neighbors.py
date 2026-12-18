"""Counterfactual neighbor replay only. No extra images may be collected by the live worker."""
from collections import Counter
from fractions import Fraction
from pathlib import Path
import json
import sys

from generic_agents.smoke_sequence import _box,_aligned
from scripts.fire_alert_video import checked,save
from scripts.fire_wire_compare import schedules,POLICY

NEIGHBOR = dict(low=.4,high=.5,overlap=.30,max_ms=250)


def previous(rows,indices,allowed,scale,*,one):
    """Choose by the observed score alone. The candidate must come from inside the read."""
    if not 1<=len(indices)<=5 or len(set(indices))!=len(indices):
        raise ValueError('Ambiguous camera batch')
    if any(rows[i]['primary']>=NEIGHBOR['high'] for i in indices):
        return []
    choices=[]
    for i in indices:
        if (i<=0 or i not in allowed or rows[i]['primary']<NEIGHBOR['low'] or
                not _box(rows[i]['box'])):
            continue
        dt=(rows[i]['pts']-rows[i-1]['pts'])*Fraction(scale)
        if 0<dt<=Fraction(NEIGHBOR['max_ms'],1000):
            choices.append(i)
            if one:
                break
    return choices


def confirms(rows,i):
    if i<=0:
        return False
    a,b=rows[i-1],rows[i]
    return bool(a['primary']>=NEIGHBOR['high'] and a['jpeg']!=b['jpeg'] and
                _box(a['box']) and _box(b['box']) and _aligned(a['box'],b['box'],NEIGHBOR['overlap']))


def phases(rows,scale,*,continuous=False):
    out=Counter()
    for phase,start,seq,groups,_ in schedules(rows,[r['pts'] for r in rows],scale):
        spans=[seq] if continuous else groups
        eligible={i for group in spans for last,i in zip(group,group[1:]) if i-last>=2}
        main=any(rows[i]['primary']>=.5 for i in seq)
        out.update(runs=1,samples=len(seq),main=main)
        for name,one in (('single',True),('all',False)):
            calls=[i for g in groups for i in previous(rows,g,eligible,scale,one=one)]
            out[name+'_calls']+=len(calls)
            out[name+'_gain']+=int(not main and any(confirms(rows,i) for i in calls))
    return out


def replay(rows,scale,batches):
    """Never bridge a reconnect, unknown time, previous sample or source loop boundary."""
    from generic_agents.fire_media_clock import UNKNOWN
    result=Counter()
    pairs=[]
    for batch in batches:
        prior=None
        eligible=set()
        seq=[]
        for img in batch['frames']:
            i=img['frame']
            if img['jpeg']!=rows[i]['jpeg'] or img['alarm']!=(rows[i]['primary']>=.5):
                raise ValueError('Live input does not match archive')
            seq.append(i)
            if prior and prior['pts']!=UNKNOWN and img['pts']!=UNKNOWN:
                dt=img['pts']-prior['pts']
                if (0<dt<=2_000_000 and i-prior['frame']==img['ordinal']-prior['ordinal']>=2 and
                        abs(float(Fraction(scale)*(rows[i]['pts']-rows[prior['frame']]['pts']))-dt/1e6)<.003):
                    eligible.add(i)
            prior=img
        for name,one in (('single',True),('all',False)):
            chosen=previous(rows,seq,eligible,scale,one=one)
            result[name+'_calls']+=len(chosen)
            hits=[i for i in chosen if confirms(rows,i)]
            result[name+'_groups']+=bool(hits)
            if not one:
                pairs.extend((i-1,i) for i in hits)
    return dict(counts=result,pairs=pairs)


def analyze(folder,ledgers,live):
    clips,totals,continuous={},{},{}
    for key,digest in sorted(ledgers.items()):
        name,kind=key.split('/')
        if not name.isalnum() or kind not in ('source','relay'):
            raise ValueError('Unexpected clip key')
        rows=json.loads(checked(folder/key/'result.json',digest))['rows']
        # The time base comes from the checksum-pinned source manifest.
        from scripts.fire_wire_probe import source
        entry,_,clock=source(folder.parent/'FIRESENSE',name)
        if len(rows)!=len(clock) or any(r['pts']!=clock[i] or r['frame']!=i for i,r in enumerate(rows)):
            raise ValueError('Different timeline')
        scale=entry['time_base']
        result=phases(rows,scale)
        carry=phases(rows,scale,continuous=True)
        part=kind+'_'+name[:3]
        totals.setdefault(part,Counter()).update(result)
        continuous.setdefault(part,Counter()).update(carry)
        clips[key]=dict(phases=result,continuous=carry,streams={})
        if kind=='relay':
            for label,record in live.items():
                if name in record:
                    clips[key]['streams'][label]=replay(rows,scale,record[name]['batches'])
    return dict(policy=NEIGHBOR,inputs=ledgers,clips=clips,totals=totals,continuous=continuous)


if __name__=='__main__':
    folder=Path(sys.argv[1]).resolve()
    plan,digest=sys.argv[2:4]
    if Path(plan).name!=plan:
        raise ValueError('Invalid plan path')
    source_plan=json.loads(checked(folder/plan,digest))
    if source_plan['rule']!=POLICY or len(source_plan['inputs'])!=44:
        raise ValueError('Unexpected evaluation set')
    inputs={}
    for arg in sys.argv[4:]:
        label,sha=arg.split('=')
        if Path(label).name!=label:
            raise ValueError('Bad trace name')
        inputs[label]=json.loads(checked(folder/label/'matched.json',sha))
    report=analyze(folder,source_plan['inputs'],inputs)
    report.update(traces=sys.argv[4:])
    print(save(folder/'neighbor-span.json',report))
    for key,result in report['totals'].items():
        print(key,dict(result),report['continuous'][key]['all_calls'],report['continuous'][key]['all_gain'])
    for key,clip in report['clips'].items():
        for label,item in clip['streams'].items():
            if item['pairs']:
                print(key,label,len(item['pairs']),item['pairs'][:6])
