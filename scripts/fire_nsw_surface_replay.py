"""Recompute local background after excluding historical water and stationary-source pixels."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from multiprocessing import get_context
import os
from pathlib import Path
import sys

from generic_agents import fire_hsd, fire_thermal
from scripts import fire_nsw_compare as study
from scripts import fire_nsw_handover as backup
from scripts import fire_nsw_surface as surface
from scripts.fire_nsw_archive import require
from scripts.fire_nsw_conditions import MASKS
from scripts.fire_nsw_mask_source import cases
from scripts.fire_nsw_review import load_masks, RESULTS
from scripts.fire_occurrence_source import digest, publish, verified_json

SOURCE='2a752abb1a75b1d1a2c88d861ecac96ce1b456b8b3864ea46cc83da0dd7f5683'


def masks(cells,pixel):
    require(len(cells)==441,'Incomplete background evidence')
    x,y=pixel
    excluded={}
    for index,status in enumerate(cells):
        require(status==surface.status(status['total'],status['known'],status['frequent'],status['static_days']),
                'Modified footprint class')
        i,j=index%21-10,index//21-10
        if max(abs(i),abs(j))>1 and status['exclude']:
            excluded[x+i,y+j]=status
    return excluded


def recalc(sample,frozen,exclude):
    raw,=fire_thermal.assess_series([sample])
    require(list(sample.pixel)==frozen['pixel'] and sample.observed13_at.isoformat()==frozen['observed13_at']
            and all(raw[k]==frozen[k] for k in (*study.service._FIELDS,'quality','anomaly')),
            'Changed original brightness, clock or reference judgment')
    revised=replace(sample,grid={p:v for p,v in sample.grid.items() if p not in exclude})
    require(sample.pixel in revised.grid,'Removed centre')
    after,=fire_thermal.assess_series([revised])
    require(all(after[k]==raw[k] for k in ('bt07_k','bt13_k','delta_k','observed_at','latitude','longitude')),
            'Observation moved')
    return dict(pixel=list(sample.pixel),quality=after['quality'],anomaly=after['anomaly'],
                radius=after.get('background_radius_px'),**{k:after.get(k) for k in study.service._FIELDS})


def measure(job):
    folder,key,point,pin,slot,current,previous,site=job
    x,y=current['pixel']
    contents=verified_json(site/'footprints'/f'{x}-{y}.json',pin)
    require(contents['point']==[x,y] and contents['policy']==surface.POLICY,'Footprint alias')
    cells=contents['cells']
    exclude=masks(cells,(x,y))
    sat8=key.startswith('H08-')
    segment=fire_hsd.segment_number(*point)
    def one(offset,frozen):
        if not study.eligible(frozen):
            return frozen
        stamp=slot+timedelta(minutes=offset)
        if sat8:
            bands=[(folder/backup.band_file(stamp,b,segment)[0]).read_bytes() for b in (7,13)]
        else:
            bands=[study.service._read(folder,stamp,segment,b) for b in (7,13)]
        sample=fire_hsd.thermal_sample(*bands,stamp,'Himawari-8' if sat8 else 'Himawari-9',*point)
        require(sample.pixel==(x,y),'Neighbouring scan drift')
        return recalc(sample,frozen,exclude)
    new=one(0,current)
    old=one(-10,previous)
    return key,dict(center=cells[220],masked=len(exclude),static=sum(r['static'] for r in exclude.values()),
                    water=sum(r['water']=='majority' for r in exclude.values()),
                    incomplete=sum(r['water']=='incomplete' for r in exclude.values()),
                    before=study.screen(current,previous),after=study.screen(new,old),
                    changed=any(new.get(k)!=current.get(k) for k in ('background_count','background07_k','background_delta_k')),
                    current=new,previous=old)


def jobs(root,site,rows):
    water=verified_json(site/'surface.json',SOURCE)
    require(water['plan']==surface.PLAN and water['policy']==surface.POLICY,'Unknown surface policy')
    original=verified_json(root/'later/comparison.json',RESULTS['later'])
    predictions=verified_json(root/'later/predictions.json',original['prediction'])
    study.archive.checked_files(root,'later',predictions['files'])
    backup.checked(root/'handover',backup.requests(backup.plan(root)))
    stations=study.samples(root,'later')
    for key,r in rows.items():
        if not r['eligible']:
            continue
        slot,point=stations[key.removeprefix('H08-')]
        require(slot==r['slot'] and (key.startswith('H08-')==(r['satellite']==8)),'Wrong scan')
        folder=root/('handover' if r['satellite']==8 else 'later')
        current=r['current']
        pin=water['pages']['%d-%d'%tuple(current['pixel'])]
        previous=r['previous'] if r['satellite']==8 else predictions['records'][key]['previous']
        yield folder,key,point,pin,datetime.fromisoformat(slot),current,previous,site


def counts(entries):
    return dict(samples=len(entries),changed=sum(t['changed'] for t in entries),
                prior_thermal_source=sum(t['center']['static'] for t in entries),
                center_water=dict(Counter(t['center']['water'] for t in entries)),
                any_static=sum(t['static']>0 for t in entries),
                any_water=sum(t['water']>0 for t in entries),
                any_incomplete=sum(t['incomplete']>0 for t in entries),
                transitions={method:dict(Counter(f"{t['before'][method]}-{t['after'][method]}" for t in entries))
                             for method in ('primary','repeat')})


def run(root,cloud,site):
    rows=cases(root)
    visibility=load_masks(cloud/'masks.json',MASKS)
    queue=list(jobs(root,site,rows))
    require(len(queue)==319 and {t[1] for t in queue}==visibility.keys(),'Incomplete cohort')
    with ProcessPoolExecutor(4,mp_context=get_context('spawn')) as pool:
        results={}
        for k,t in pool.map(measure,queue,chunksize=2):
            require(t['before']=={method:rows[k][method] for method in study.RULES},'Prior classification changed')
            results[k]=t
            if len(results)%50==0:
                print(len(results),'of',len(queue),flush=True)
    require(results.keys()==visibility.keys(),'Incomplete results')
    overall={tag:counts([v for k,v in results.items() if rows[k]['tag']==tag]) for tag in study.TAGS}
    clear_missed=counts([v for k,v in results.items() if rows[k]['tag']=='wildfire' and not v['before']['repeat']
                         and visibility[k]['mask'] in ('clear','probably_clear')])
    publish(site/'comparison.json',dict(acceptance=False,field_evidence=False,surface=SOURCE,masks=MASKS,
            records=results,counts=overall,clear_missed=clear_missed))
    print(digest((site/'comparison.json').read_bytes()),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:]))
