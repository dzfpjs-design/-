"""Paired full-frame and single crop checks on previously opened FIRESENSE videos only."""
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
import sys
from time import perf_counter

from generic_agents.fire_cue_crop import eligible, recheck
from generic_agents.smoke_detector import _decode
from scripts.fire_alert_video import checked, save
from scripts.fire_interval_replay import LOCKS
from scripts.fire_quality_compare import inputs, require, PRIMARY, SECONDARY
from scripts.fire_wire_compare import offsets


def videos(folder,detail):
    pins = {}
    for name,pin in LOCKS.items():
        data = json.loads(checked(folder/name,pin))
        require(pins.keys().isdisjoint(data))
        pins.update(data)
    for name,pts,scale,relay,high in inputs(folder.parent/'FIRESENSE',folder,detail):
        src = folder/name/'source'
        raw = json.loads(checked(src/'result.json',pins[name+'/source']))
        plan = json.loads(checked(src/'plan.json',raw['plan']))
        require((plan['primary'],plan['secondary'],plan['threshold'])==(PRIMARY,SECONDARY,.5))
        rel = json.loads(checked(folder/name/'relay/result.json',pins[name+'/relay']))
        require(raw['key']==rel['key'])
        original = raw['rows'][:len(pts)]
        require([r['pts'] for r in original]==pts and all(r['frame']==i for i,r in enumerate(original)))
        for path,rows in ((src,original),(folder/name/'relay',relay),(detail/name/'relay90',high)):
            yield name,path,rows,pts,scale


def count(rows,hits,seqs):
    totals = Counter()
    for seq in seqs:
        alarm = next((i for i in seq if rows[i]['primary']>=.5),None)
        crop = next((i for i in seq if i in hits),None)
        totals['starts'] += 1
        totals['primary'] += alarm is not None
        totals['new'] += alarm is None and crop is not None
        totals['earlier'] += alarm is not None and crop is not None and crop<alarm
    return totals


def run(folder,detail,destination):
    from scripts import fire_lens_detect as lens
    lens.init()
    results,totals = {},{}
    for name,path,rows,pts,scale in videos(folder,detail):
        key = name+'/'+path.name
        records = []
        for i,r in enumerate(rows):
            if eligible(r['primary'],r['secondary'],r['secondary_box']):
                raw = checked(path/('%06d.jpg'%i),r['jpeg'])
                start = perf_counter()
                extra = recheck(_decode(raw),r['secondary_box'],lens.pair.primary)
                elapsed = (perf_counter()-start)*1000
                records.append(dict(frame=i,jpeg=r['jpeg'],primary=r['primary'],
                                    secondary=r['secondary'],ms=round(elapsed,3),**extra))
        hits = {v['frame'] for v in records if v['confirmed']}
        stats = count(rows,hits,offsets(pts,Fraction(scale)))
        stats.update(frames=len(rows),eligible=len(records),matched=len(hits),
                     over=sum(v['score']>=.5 for v in records))
        totals.setdefault(path.name+'_'+name[:3],Counter()).update(stats)
        results[key] = dict(records=records,stats=stats)
    require(len(results)==66)
    print(json.dumps(totals,sort_keys=True))
    print(save(destination,dict(clips=results,totals=totals,primary=PRIMARY,secondary=SECONDARY,
                                automatic_alarm=False,accepted_events=0,training=False,field_evidence=False)))


if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
