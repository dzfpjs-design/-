"""Land comparison after the original paired experiment. Do not replace or pool earlier results."""
from collections import defaultdict
from datetime import datetime
import os
from pathlib import Path
import sys

from scripts import fire_tas_polar as polar, fire_tas_surface as site, fire_tas_replay as thermal
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

COHORTS = (polar.STRICT, 'fa3864f1117e2807a7f69f1e9326df77891d5cc997ba346ad855cd56d5cf0edb')
# Use neither previous decisions nor human error labels to choose a control.
OFFSETS = (6,-6,9,-9,12,-12,15,-15,18,-18,21,-21,24,-24)


def supports_land(center):
    # A stable land-like footprint is not a certified field negative.
    return (center['known']==center['total'] and center['total']>0 and center['frequent']==0
            and center['static_days']==0 and not center['exclude'])


def choose(item,hull,tree,nearby,physical):
    x,y = item['pixel']
    tested = []
    for offset in OFFSETS:
        lat,lon = polar.nsw._coordinates(x+offset,y)
        point = polar.Point(lon,lat)
        if (not hull.contains(point) or len(tree.query(point,predicate='dwithin',distance=polar.RANGE))
                or any(point.distance(q)<=polar.RANGE for q,_ in nearby)):
            continue
        require(polar.nsw._pixel(lat,lon)==(x+offset,y) and
                polar.nsw.segment_number(lat,lon)==item['segment'],'Scan row mismatch')
        center = physical((x+offset,y))
        tested.append(dict(offset=offset,center=center))
        if supports_land(center):
            return tested,dict(lat=lat,lon=lon,pixel=[x+offset,y])
    return tested,None


def select(nsw,registry,folders,dest,occurrence):
    import rasterio
    from rasterio.transform import from_origin
    rows = polar.boundaries(registry)
    hull = polar.MultiPoint([g.representative_point() for _,g in rows]).convex_hull
    records = list(polar.detections(nsw))
    history = defaultdict(set)
    for stamp,s in records:
        if s['kind']=='2':
            history[polar.nsw._pixel(s['lat'],s['lon'])].add(stamp.date())
    _,points,tree,_ = polar.events(rows,records)
    plans = []
    seen = set()
    with rasterio.open(site.table(occurrence),driver='GTiff') as tile:
        step = 1/site.surface.SCALE
        require(tile.crs.to_epsg()==4326 and tile.transform.almost_equals(from_origin(*site.ORIGIN,step,step),1e-11)
                and tile.width==tile.height==40000 and tile.count==1 and tile.dtypes==('uint8',),
                'Invalid surface grid')
        for folder,pin in zip(folders,COHORTS,strict=True):
            plan = []
            for item in verified_json(folder/'plan.json',pin)['cases']:
                slot = datetime.fromisoformat(item['slot'])
                require(slot not in seen,'Previously used scene')
                seen.add(slot)
                day = datetime.fromisoformat(item['polar']).astimezone(polar.ZONE).date()
                static = site.days_before(history,slot)

                def center(pixel):
                    return site.surface.footprint({site.ORIGIN:tile},pixel,static,origin=site.ORIGIN)[220]

                trials,loc = choose(item,hull,tree,polar.context(points,day),center)
                old = item.get('control',{}).get('pixel')
                plan.append(dict(event=item['id'],tried=trials,original=old,
                                 same=bool(loc and loc['pixel']==old),selected=loc))
            plans.append(plan)
    result = dict(cohorts=COHORTS,panels=plans,offsets=OFFSETS,water=site.OCCURRENCE,
                  acceptance=False,field_evidence=False,training=False,negative_truth=False)
    publish(dest/'selection.json',result)
    print(digest((dest/'selection.json').read_bytes()),
          [(len(p),sum(r['same'] for r in p),sum(bool(r['selected']) for r in p)) for p in plans])


def score(folders,dest,proof):
    selected = verified_json(dest/'selection.json',proof)
    outputs = []
    for folder,pin,rows,result_pin in zip(folders,COHORTS,selected['panels'],site.cloud.RESULTS,strict=True):
        previous = verified_json(folder/'comparison.json',result_pin)
        old = verified_json(folder/'predictions.json',previous['predictions'])
        recipe = verified_json(folder/'protocol.json',old['protocol'])
        require(recipe['source']==pin, 'Different parent')
        files = thermal.checked(folder/'scans',recipe['files'],old['manifest'])
        answers = []
        for case,choice in zip(verified_json(folder/'plan.json',pin)['cases'],rows,strict=True):
            require(case['id']==choice['event'],'Different assignment')
            if not choice['selected']:
                continue
            keys,_,meta = thermal.plan([case | dict(control=choice['selected'])])
            key, = [k for k,v in meta.items() if v['tag']=='control']
            raw = thermal.sample((folder/'scans',key,keys[key],files))
            if choice['same']:
                require(raw==old['rows'][key],'Different frozen cell')
            answers.append(thermal.outcome(meta[key],raw) | dict(same=choice['same'],point=choice['selected']))
        outputs.append(dict(summary=thermal.summarize(answers)['control'],rows=answers))
    publish(dest/'controls.json',dict(selection=proof,panels=outputs,acceptance=False,field_evidence=False))
    print(digest((dest/'controls.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    nsw,registry,a,b,dest,water = map(Path,sys.argv[1:7])
    if len(sys.argv)==7:
        select(nsw,registry,[a,b],directory(dest),water)
    else:
        score([a,b],dest,sys.argv[7])
