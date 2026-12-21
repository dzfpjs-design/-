"""Lock a historical comparison and a separate unopened set of Queensland AHI files."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys

from shapely.geometry import Point
from shapely import STRtree

from scripts import fire_qld_polar as polar, fire_nsw_compare as study
from scripts.fire_nsw_archive import directory, require, satellite
from scripts.fire_occurrence_source import digest, publish, verified_json

REFERENCE = '1fc36b6b62d19a7e30f142483cd7c1ec2afcc071c1449f68c7eafaeced2f642d'
STAGES = ('development', 'reserved')


def band_file(slot, band, part):
    require(part in (7,8) and band in (7,13) and slot.tzinfo==polar.UTC
            and not slot.minute%10 and not slot.second and not slot.microsecond,
            'Invalid Queensland scan')
    name,url = satellite.segment(slot,band)
    revised = name.replace('_S0910.',f'_S{part:02d}10.')
    if polar.tas.version(slot)=='H08':
        revised = revised.replace('HS_H09_', 'HS_H08_')
        url = url.replace('noaa-himawari9.', 'noaa-himawari8.')
    return revised,url.replace(name,revised)


def sources(items):
    files = {}
    for row in items:
        when = datetime.fromisoformat(row['slot'])
        require(row['satellite']==polar.tas.version(when)==polar.tas.version(when-polar.STEP)
                and row['segment']==polar.tas.nsw.segment_number(row['lat'],row['lon'])
                and list(polar.tas.nsw._pixel(row['lat'],row['lon']))==row['pixel'],
                'Incorrect case pixel or platform')
        for start in (when-polar.STEP,when):
            for band in (7,13):
                name,url = band_file(start,band,row['segment'])
                files[name] = url
    return files


def control(item, polygons, periods, footprints, hot, occupied):
    # Same native scan line. Require evidence of mapped land, never infer a true negative.
    t = datetime.fromisoformat(item['polar'])
    x,y = item['pixel']
    for delta in (12,-12,16,-16,20,-20,24,-24):
        cell = (x+delta,y)
        if cell in occupied:
            continue
        lat,lon = polar.tas.nsw._coordinates(*cell)
        point = Point(lon,lat)
        if not any(polygons[i].is_valid and polygons[i].contains(point) for i in footprints.query(point)):
            continue
        if any(periods[i] is None or periods[i][0]-polar.OFFSET-polar.PAD<=t<=periods[i][1]+polar.OFFSET+polar.PAD
               for i in footprints.query(point,predicate='dwithin',distance=polar.RANGE)):
            continue
        if any(abs(t-stamp)<=polar.PAD and abs(xy[0]-lon)<=polar.RANGE and abs(xy[1]-lat)<=polar.RANGE
               and point.distance(Point(xy))<=polar.RANGE for offset in (-1,0,1)
               for xy,stamp in hot[t.date()+timedelta(days=offset)]):
            continue
        require(polar.tas.nsw._pixel(lat,lon)==cell and
                polar.tas.nsw.segment_number(lat,lon)==item['segment'], 'Control moved')
        occupied.add(cell)
        return dict(lat=lat,lon=lon,pixel=list(cell))
    return None


def plan(root,out):
    reference = verified_json(out/'reference.json',REFERENCE)
    require(reference['program']==digest(Path(polar.__file__).read_bytes()),'Selection code changed')
    previous = polar.prior(root)
    items = reference['cases']+reference['interference']
    records = list(polar.records(out/'州火场登记'))
    polygons = [g for _,g in records]
    periods = [polar.window(p) for p,_ in records]
    footprints = STRtree([g if g.is_valid else g.envelope for g in polygons])
    hot = defaultdict(list)
    for t,xy,*_ in polar.overpasses(root):
        hot[t.date()].append((xy,t))
    occupied = {tuple(c['pixel']) for c in items}
    for c in items:
        c['control'] = control(c,polygons,periods,footprints,hot,occupied)
    partitions = {}
    for stage in STAGES:
        group = [c for c in items if (c['year']==2023)==(stage=='development')]
        files = sources(group)
        require(all(datetime.strptime(k[7:20],'%Y%m%d_%H%M').replace(tzinfo=polar.UTC)
                    not in previous for k in files),'Existing time exposure')
        partitions[stage] = dict(items=group,files=files)
        print(stage,len(group),len(files),'control',sum(bool(c['control']) for c in group))
    dev,hold = partitions.values()
    require(not dev['files'].keys() & hold['files'].keys() and
            not {c['id'] for c in dev['items']} & {c['id'] for c in hold['items']},
            'Reserved case leakage')
    # Time-separated only. Repeated geography must not be presented as station independence.
    for a in dev['items']:
        a['same_area'] = any(max(abs(x-y) for x,y in zip(a['pixel'],b['pixel'],strict=True))<=20
                             for b in hold['items'])
    publish(out/'panels.json',dict(source=REFERENCE,program=digest(Path(__file__).read_bytes()),
                rules=study.rules(), partitions=partitions,**polar.OFFLINE))
    print('plan',digest((out/'panels.json').read_bytes()))


def acquire(out,pin,stage):
    data = verified_json(out/'panels.json',pin)
    require(data['program']==digest(Path(__file__).read_bytes()) and stage in STAGES, 'Plan changed')
    group = data['partitions'][stage]
    urls = sources(group['items'])
    require(urls==group['files'], 'Unexpected download')
    folder = directory(out/stage)
    if (folder/'scans.json').exists():
        raise ValueError('Use the frozen archive, not a new download')
    def fetch(key):
        p = folder/key
        require(p.resolve()==p.absolute() and not (folder/(key+'.source')).is_symlink(),'Unsafe download')
        return satellite.fetch(folder,key,urls[key])

    with ThreadPoolExecutor(5) as pool:
        futures = {pool.submit(fetch,k):k for k in sorted(urls)}
        pins,failed = {},[]
        for job in as_completed(futures):
            key = futures[job]
            try:
                pins[key] = job.result()
            except (OSError, ValueError) as exc:
                failed.append((key,type(exc).__name__))
                if len(failed)==1:
                    print('Incomplete download',failed[0],flush=True)
                continue
            if len(pins)%40==0:
                print(stage,len(pins),len(urls),flush=True)
    require(not failed, f'{len(failed)} incomplete downloads; retry from saved files')
    publish(folder/'scans.json',dict(plan=pin,stage=stage,files=pins,**polar.OFFLINE))
    print('segments',stage,len(pins),sum(v is None for v in pins.values()),
          digest((folder/'scans.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    if len(sys.argv)==3:
        plan(Path(sys.argv[1]),Path(sys.argv[2]))
    else:
        _,out,pin,stage = sys.argv
        acquire(Path(out),pin,stage)
