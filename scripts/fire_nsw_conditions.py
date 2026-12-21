"""Describe paired retrospective anomalies, with every unscored observation retained."""
from collections import Counter
from pathlib import Path
import os
from statistics import median
import sys

from scripts.fire_nsw_archive import require
from scripts.fire_nsw_mask import PLAN, INDEX
from scripts.fire_nsw_mask_source import cases
from scripts.fire_nsw_review import load_masks
from scripts.fire_occurrence_source import publish, digest

MASKS='05474d6bb2607f1d70d318ce90b84e45bca9467105614063a82f8c542fe39362'
CLEAR=('clear','probably_clear')
LABELS=('wildfire','prescribed','control')


def strength(row):
    # The same two local increments as the original consecutive scan rule.
    return min(row['current']['excess07_k'],row['current']['excess_delta_k'])


def summarize(rows):
    eligible=[r for r in rows if r['eligible']]
    missed=[r for r in eligible if not r['repeat']]
    normal=[r for r in missed if r['cmsk'] in CLEAR]
    return dict(total=len(rows),eligible=len(eligible),unavailable=len(rows)-len(eligible),
                primary=sum(r['primary'] for r in eligible),repeat=len(eligible)-len(missed),
                detected=dict(Counter(r['cmsk'] for r in eligible if r['repeat'])),
                missed=dict(Counter(r['cmsk'] for r in missed)),
                clear_missed=len(normal),
                clear_weak=sum(strength(r)<(4 if r['light']=='day' else 2.5) for r in normal))


def cross_check(case,ref):
    require(case['event']==ref['event'] and ref['tag']=='control' and case['tag']!='control'
            and case['satellite']==ref['satellite'] and case['slot']==ref['slot']
            and case['current']['pixel']!=ref['current']['pixel'],'Unpaired nearby cell')
    if not all(t['eligible'] and t['cmsk'] in CLEAR for t in (case,ref)) or case['light']!=ref['light']:
        return None
    delta=round(strength(case)-strength(ref),4)
    return dict(tag=case['tag'],light=case['light'],repeat=case['repeat'],
                excess_over_control_k=delta,interior=case['interior'])


def relation(pairs):
    values=[r['excess_over_control_k'] for r in pairs]
    return dict(pairs=len(values),higher=sum(x>0 for x in values),equal=values.count(0),
                lower=sum(x<0 for x in values),median_k=round(median(values),4) if values else None)


def evaluate(root,folder):
    rows=cases(root)
    masks=load_masks(folder/'masks.json',MASKS)
    require(masks.keys()=={k for k,row in rows.items() if row['eligible']},'Unmatched masks')
    groups={label:[] for label in LABELS}
    for key,row in rows.items():
        r=row.copy()
        if r['eligible']:
            mask=masks[key]
            require(mask['slot']==r['slot'] and mask['satellite']==r['satellite']
                    and mask['flag']==0 and r['light'] in ('day','night'),'Unmatched conditions')
            r['cmsk']=mask['mask']
        groups[r['tag']].append(r)
    require(all(len(v)==len({r['event'] for r in v}) for v in groups.values()),'Duplicate event')
    controls={r['event']:r for r in groups['control'] if r['eligible']}
    matched={}
    for case in groups['wildfire']+groups['prescribed']:
        ref=controls.get(case['event'])
        if ref and case['eligible']:
            pair=cross_check(case,ref)
            if pair is not None:
                require(case['event'] not in matched,'Ambiguous event')
                matched[case['event']]=pair
    lags=[v['lag_s'] for v in masks.values()]
    cloud_delay=dict(min_s=min(lags),max_s=max(lags),median_s=median(lags),
                     over_ten_minutes=sum(s>600 for s in lags),over_hour=sum(s>3600 for s in lags),
                     scans=len({(v['slot'],v['satellite']) for v in masks.values()}))
    by_tag={k:summarize(v) for k,v in groups.items()}
    by_light={k:{light:summarize([r for r in v if r['eligible'] and r['light']==light]) for light in ('day','night')}
              for k,v in groups.items()}
    by_pair={k:{light:relation([v for v in matched.values() if v['tag']==k and not v['repeat']
                            and (light=='all' or v['light']==light)]) for light in ('all','day','night')}
             for k in ('wildfire','prescribed')}
    return dict(acceptance=False,field_evidence=False,masks=MASKS,selection=PLAN,inventory=INDEX,
                cloud_delay=cloud_delay,by_tag=by_tag,eligible_by_light=by_light,
                paired_clear_missed=by_pair,paired_clear=matched)


if __name__=='__main__':
    os.umask(0o077)
    folder=Path(sys.argv[2])
    data=evaluate(Path(sys.argv[1]),folder)
    publish(folder/'conditions.json',data)
    print(data['paired_clear_missed']['wildfire'],digest((folder/'conditions.json').read_bytes()))
