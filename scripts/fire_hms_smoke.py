"""Compare opened MTBS/WFIGS events with NOAA HMS GOES smoke outlines.

The interval is the analyst's image sequence, not plume lifetime. An intersection
is retrospective context, never proof of origin, alert delivery or a ground camera label.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_rtdetr_private import verified

ARCHIVE = 'https://satepsanone.nesdis.noaa.gov/pub/FIRE/web/HMS/Smoke_Polygons/Shapefile/Annual_Bundles/'
PINS = {2023:'82ba53f45cc426845936c0a56b3cef4a6d7fc66fc76e5ec0648351a5911a799c',
        2024:'8da3b235756f34a0492598e1ba578b6f5fb4fd6d59289df74f7ba8bd9d3e1a0b',
        2025:'ef24aa9f38382a47c732c601ba6dbfbb61b8860b124ad13a295ef1a4b0155ab7'}
EVENTS = '09c812b8977690f31bb63bbef1bd6e70e6b5b21897bece113450757de3563959'
DAY = 86400
DENSITY = {'Light':1,'Medium':2,'Heavy':3}


def source(folder, year, fetch):
    name = f'hms_smoke{year}.zip'
    dest = folder/name
    if fetch and not dest.exists():
        with urlopen(ARCHIVE+name, timeout=60) as response:
            raw = response.read(20_000_001)
        check(len(raw)<=20_000_000 and sha256(raw).hexdigest()==PINS[year], 'Unexpected HMS file')
        publish(dest,raw)
    return verified(dest,PINS[year])


def minute(text):
    value = datetime.strptime(text,'%Y%j %H%M').replace(tzinfo=timezone.utc)
    check(value.strftime('%Y%j %H%M')==text,'Not a calendar minute')
    return int(value.timestamp())


@dataclass(frozen=True)
class Outline:
    index: str
    satellite: str
    density: str
    start: int
    end: int
    shape: object


def parse(blob,year):
    import shapefile
    from pyproj import CRS
    from shapely.geometry import Polygon
    counts = Counter()
    rows = []
    dates = set()
    with ZipFile(BytesIO(blob)) as archive:
        path = f'hms_smoke{year}.'
        check(len(archive.infolist())==4 and sum(e.file_size for e in archive.infolist())<32_000_000)
        check(CRS.from_wkt(archive.read(path+'prj').decode()).to_epsg()==4326)
        streams = {k: BytesIO(archive.read(path+k)) for k in ('shp','shx','dbf')}
    with shapefile.Reader(**streams) as reader:
        check(reader.shapeType==5 and reader.numRecords==reader.numShapes)
        for i,r in enumerate(reader.iterShapeRecords()):
            counts['total']+=1
            a=r.record.as_dict()
            start,end=minute(a['Start']),minute(a['End'])
            check(int(a['Start'][:4])==year and 0<=end-start<=DAY
                  and a['Density'] in DENSITY and len(r.shape.parts)==1)
            dates.add(start//DAY)
            geom = Polygon(r.shape.points)
            if not geom.is_valid or geom.is_empty or geom.bounds[2]-geom.bounds[0]>180:
                counts['geometry_excluded']+=1
            elif a['Satellite'] not in ('GOES-EAST','GOES-WEST'):
                counts['non_goes']+=1
            else:
                counts['goes']+=1
                rows.append(Outline(f'{year}-{i}',a['Satellite'],a['Density'],start,end,geom))
        check(counts['total']==reader.numRecords)
    return rows,dates,counts


def days(start,end):
    return range(int(start//DAY),int((end-1)//DAY)+1)


class Context:
    def __init__(self, outlines, dates):
        self.dates=dates
        self.by_date=defaultdict(list)
        for o in outlines:
            for day in range(o.start//DAY,o.end//DAY+1):
                self.by_date[day].append(o)

    def point(self, stamp, pos):
        # Acquisition minutes in FIRMS may contain an exposure anywhere in [t,t+60).
        # Require the entire minute inside the image sequence. A single nominal image
        # time cannot establish this. Retain all intersecting polygons for display.
        return sorted((o for o in self.by_date.get(stamp//DAY,())
                       if o.start<=stamp and stamp+60<=o.end and o.shape.contains(pos)),
                      key=lambda o:(-DENSITY[o.density],o.start,o.end,o.index))

    def window(self, t0, t1, geom):
        check(t1>t0)
        observed,partial=set(),set()
        for day in days(t0,t1):
            for o in self.by_date.get(day,()):
                if o.start>=t1 or o.end<t0 or not o.shape.intersects(geom):
                    continue
                if o.shape.intersection(geom).area<=0:
                    continue
                if t0<=o.start and o.end<t1:
                    observed.add(o.index)
                else:
                    partial.add(o.index)
        return dict(inside=len(observed),straddling=len(partial),
                    no_daily_record=not set(days(t0,t1)).issubset(self.dates))


def analyze(case,geom,context):
    from shapely.geometry import Point
    start,end=case['start'],case['end']
    span=min(end-start,DAY)
    after=context.window(start,start+span,geom)
    before=context.window(start-span,start,geom)
    hits=[]
    for idx,signal in enumerate(case['points']):
        t=signal['t']
        pos=Point(signal['lon'],signal['lat'])
        check(start<=t and t+60<=end and t%60==0 and signal['quality']
              and signal['kind']=='0' and geom.covers(pos),'Detached polar observation')
        matches=context.point(t,pos)
        prior=context.point(t-DAY,pos)
        hits.append(dict(index=idx, t=t, current=[o.index for o in matches],
                         previous=[o.index for o in prior],
                         date_gap=any(m//DAY not in context.dates for m in (t,t-DAY))))
    exact=[h for h in hits if h['current']]
    return dict(key=case['key'],irwin=case['irwin'],before=before,after=after,span=span,points=hits,
                points_in_smoke=len(exact),first=min((h['t'] for h in exact),default=None),
                previous_points=sum(bool(h['previous']) for h in hits))


def summarize(cases):
    def n(fn):
        return sum(bool(fn(r)) for r in cases)
    return dict(cases=len(cases),polar=n(lambda r:r['points']),
                smoke=n(lambda r:r['after']['inside']),prior_smoke=n(lambda r:r['before']['inside']),
                smoke_both=n(lambda r:r['after']['inside'] and r['before']['inside']),
                missing_date=n(lambda r:r['after']['no_daily_record'] or r['before']['no_daily_record']),
                common=n(lambda r:r['points_in_smoke']),previous=n(lambda r:r['previous_points']),
                common_both=n(lambda r:r['points_in_smoke'] and r['previous_points']),
                point_missing_date=n(lambda r:any(p['date_gap'] for p in r['points'])),
                points=sum(len(r['points']) for r in cases),
                points_matched=sum(r['points_in_smoke'] for r in cases))


def run(research, out, independent, fetch=False):
    from scripts.fire_occurrence import cohort
    research=research.resolve()
    private_folder(out)
    check(out.absolute()==out.resolve() and out.is_relative_to(research))
    folder=out/'source'
    folder.mkdir(mode=0o700,exist_ok=True)
    private_folder(folder)
    verified_cases=json.loads(verified(out/'independent.json',independent))
    opened=research/'独立火情核实-1218'
    events=json.loads(verified(opened/'observations.json',EVENTS))['events']
    officials, polygons=cohort(research/'火场边界',opened/'source')
    selected={e['key']:e for e in verified_cases['events']}
    by_key={r['key']:r for r in events}
    check(len(verified_cases['events'])==len(selected)==len({x['irwin'] for x in selected.values()})==110)
    check(len(by_key)==len(events)==116 and selected.keys()<=by_key.keys())
    entries, dates, stats=[],set(),{}
    for year in PINS:
        records,covered,counts=parse(source(folder,year,fetch),year)
        stats[str(year)]=dict(counts,days=len(covered))
        entries.extend(records)
        dates.update(covered)
    context=Context(entries,dates)
    cases=[]
    for official,geom in zip(officials,polygons,strict=True):
        key=official['key']
        if key not in selected:
            continue
        item=by_key[key]
        check(not item['parent'] and not selected[key]['reasons']
              and all(official[k]==item[k]==selected[key][k]
                      for k in ('irwin','identifier','map_id','fire_id','start','end','key')))
        cases.append(analyze(item,geom,context))
    check(len(cases)==len(selected))
    wanted={idx for c in cases for p in c['points'] for idx in p['current']+p['previous']}
    layers={o.index:dict(satellite=o.satellite,start=o.start,end=o.end,density=o.density)
            for o in entries if o.index in wanted}
    report=dict(independent=independent,original=EVENTS,archives={str(y):s for y,s in PINS.items()},
                coverage=stats,summary=summarize(cases),cases=cases,layers=layers,
                acceptance=False,field_evidence=False,training=False,
                code=sha256(Path(__file__).read_bytes()).hexdigest())
    print(report['summary'])
    print(freeze(out/'smoke.json', report))


if __name__=='__main__':
    os.umask(0o077)
    cli=ArgumentParser(description=__doc__)
    cli.add_argument('research',type=Path)
    cli.add_argument('out',type=Path)
    cli.add_argument('independent')
    cli.add_argument('--fetch',action='store_true')
    run(**vars(cli.parse_args()))
