"""Link QPWS records to independent S-NPP observations before requesting any AHI imagery."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import re
import sys

import shapely
from shapely.geometry import Point, box, shape

from scripts import fire_qld_catalog as catalog, fire_tas_polar as tas
from scripts.fire_nsw_archive import directory, require, source, YEARS
from scripts.fire_occurrence_source import digest, publish, verified_json

CATALOG = '9f338b222a1f7c9fed9f17690a032902131f57616c46051cd1b282daa967f716'
ADDITIONS = {
    '火场反查与同刻前序-0204/塔州极轨/scans/scans.json':
        '5fe1bf9e802f6d47c3caf3ed01b8247354a46e8146fb849f8a38b1bc0ef5a64c',
    '火场反查与同刻前序-0204/塔州同次/scans/scans.json':
        'e182a4d71ea52e12e59afae20d5a9ce269ff112fb8021d78198b26d2503d9fd5',
    '双波段影像与弱火复核-0205/scans/scans.json':
        '15e6a2019c857a65dd3ee7b79daf7b1ed677087c75515d07385970cc542d43fd',
    '事件红外与过境对时-0206/过境核对/scans/scans.json':
        '26562271770c28752f928535860f50553d5bc738e4bef44de3ed83eb7a1cfee1',
}
UTC = timezone.utc
OFFSET = timedelta(hours=10)
PAD = timedelta(hours=24)
STEP = timedelta(minutes=10)
RANGE = .065
OFFLINE = dict(training=False, field_evidence=False, acceptance=False, publish_model=False)


def prior(root):
    times = set(tas.used(root))
    for path, pin in ADDITIONS.items():
        for k in verified_json(root/path,pin):
            require(re.match(r'^HS_H0[89]_\d{8}_\d{4}_B',k), 'Unknown prior AHI file')
            times.add(datetime.strptime(k[7:20],'%Y%m%d_%H%M').replace(tzinfo=UTC))
    require(len(times)==933, 'Reconcile previous satellite work')
    return times


def window(p):
    """Intersect the UTC and local-clock readings. Retain their union as a veto."""
    a,b = (p.get(k) for k in ('ignitiondate','outdate'))
    if type(a) is not int or type(b) is not int or a>=b:
        return None
    start,end = [datetime.fromtimestamp(v/1000,UTC) for v in (a,b)]
    return start, end-OFFSET


def overlaps(a,b):
    # Ambiguous or short-lived events also compete for a hot pixel.
    if a is None or b is None:
        return True
    return max(a[0],b[0])-OFFSET <= min(a[1],b[1])+OFFSET+PAD


def records(folder):
    info = verified_json(folder/'catalog.json',CATALOG)
    pins = info['index']
    catalog.check_layer(verified_json(folder/'layer.json',pins['layer.json'])['response'])
    ids = sorted(verified_json(folder/'rows.json',pins['rows.json'])['response']['objectIds'])
    require(len(ids)==info['count']==len(set(ids)), 'Duplicate rows')
    for i in range(0,len(ids),catalog.PAGE):
        name = 'page-%05d.json'%i
        data = verified_json(folder/name,pins[name])['response']
        catalog.check_page(data,ids[i:i+catalog.PAGE])
        for f in data['features']:
            p = f['properties']
            g = shape(f['geometry'])
            require(g.geom_type in ('Polygon','MultiPolygon') and not g.is_empty
                    and 130 < g.bounds[0] <= g.bounds[2] < 160
                    and -32 < g.bounds[1] <= g.bounds[3] < -8, 'Check extent')
            yield p,g


def clean(text):
    return ' '.join((text or '').split()).casefold()


def eligible(p,g,seen):
    period = window(p)
    name = clean(p['label'])
    if (not name or seen[name]!=1 or p.get('burnstatus')!='OUT' or p.get('type') not in ('WF','PB')
            or not period or period[0]>=period[1] or not g.is_valid or g.area<=0
            or not p['area_ha'] or p['area_ha']<=0):
        return False
    if p['type']=='WF':
        return bool(re.fullmatch(r'.+/(?:np/w|bf)/\d{4}/\d+',name))
    return True


def peers(data):
    # A corrupt record is never positive evidence. Use its envelope as a conservative veto.
    shapes = [g if g.is_valid else box(*g.bounds) for p,g in data]
    tree = shapely.STRtree(shapes)
    times = [window(p) for p,_ in data]
    sharing = defaultdict(set)
    for i,(p,g) in enumerate(data):
        if times[i] is None:
            continue
        a,b,c,d = g.bounds
        for j in tree.query(box(a-RANGE,b-RANGE,c+RANGE,d+RANGE)):
            j = int(j)
            if j!=i and overlaps(times[i],times[j]) and shapes[i].distance(shapes[j])<=RANGE:
                sharing[i].add(j)
    return tree,times,sharing


def overpasses(root):
    nsw = tas.nsw
    folder = root/tas.NSW
    pins = verified_json(folder/'sources.json',nsw.INPUTS)
    for year in YEARS:
        name,url = source(year)
        path = nsw.check_source(folder/'sources',pins,name,url)
        with path.open(newline='',encoding='ascii') as stream:
            reader = csv.reader(stream)
            require(next(reader)==nsw.FIELDS,'Changed VIIRS schema')
            for line,row in enumerate(reader,2):
                lat,lon = float(row[0]),float(row[1])
                if not (-30<lat<-9 and 137<lon<155):
                    continue
                require(len(row)==len(nsw.FIELDS) and row[7:9]==['N','VIIRS'] and row[5][:4]==str(year)
                        and row[9] in ('n','l','h') and row[13] in ('D','N')
                        and math.isfinite(float(row[12])), 'Invalid reference')
                t = datetime.fromisoformat(row[5]+'T'+row[6].zfill(4)+'+00:00')
                yield t, (lon,lat), row[14], row[9], row[13], year, line


def scan(rows,path):
    tree,times,sharing = peers(rows)
    names = Counter(clean(p['label']) for p,g in rows)
    ok = {i for i,(p,g) in enumerate(rows) if eligible(p,g,names)}
    shapely.prepare([rows[i][1] for i in ok])
    hits,other = defaultdict(list), defaultdict(list)
    # Small temporal index, followed by point-in-original-perimeter tests.
    active = defaultdict(list)
    for i in sorted(ok):
        start,end = times[i]
        cursor = max(start.date(),datetime(2023,1,1).date())
        while cursor <= min(end.date(),datetime(2025,12,31).date()):
            active[cursor].append(i)
            cursor += timedelta(days=1)
    dates = {}
    for t,xy,kind,conf,phase,year,line in overpasses(path):
        day = t.date()
        other[day].append((xy,kind,t))
        if kind!='0' or conf not in ('n','h') or not active.get(day):
            continue
        if day not in dates:
            dates[day] = shapely.STRtree([rows[i][1] for i in active[day]])
        point = Point(xy)
        for idx in dates[day].query(point):
            i = active[day][idx]
            start,end = times[i]
            if start<=t and t+timedelta(minutes=1)<=end and rows[i][1].contains(point):
                hits[i].append((t,line,year,phase,xy,conf))
    return hits,other,tree,sharing,len(ok)


def slot_for(stamp, line):
    # Planning approximation only. Actual two-band line times must be checked at scoring.
    base = stamp.replace(minute=stamp.minute//10*10, second=0, microsecond=0)
    expected = timedelta(minutes=10*(line-.5)/5500)
    return min((base-STEP, base, base+STEP),key=lambda b:abs(b+expected-stamp-timedelta(seconds=30)))


def choose(rows,root):
    old = prior(root)
    hits,other,tree,sharing,eligible_count = scan(rows,root)
    reasons = Counter()
    cases,interference = [],[]
    for i,items in sorted(hits.items()):
        # Keep the first admissible minute and the original CSV order. A rejected
        # first observation may not be replaced by a more favourable later pass.
        stamp,line,year,phase,(lon,lat),conf = min(items)
        rec,g = rows[i]
        role = rec['type']
        reasons[role+'_joined']+=1
        if sharing[i]:
            reasons[role+'_competing_boundary']+=1
            continue
        if lat<=-27 or not (datetime(2023,1,2,tzinfo=UTC)<=stamp<datetime(2025,12,31,tzinfo=UTC)):
            reasons[role+'_region_or_dates']+=1
            continue
        pixel,center,radius = tas.nsw._footprint(lat,lon)
        slot = slot_for(stamp,pixel[1])
        if any(slot+STEP*j in old for j in (-2,-1,0,1)) or tas.version(slot-STEP)!=tas.version(slot):
            reasons[role+'_old_slot']+=1
            continue
        target = Point(lon,lat)
        neighbors = [(xy,kind) for delta in (-1,0,1)
                     for xy,kind,t in other[stamp.date()+timedelta(days=delta)]
                     if abs(t-stamp)<=PAD and abs(xy[0]-lon)<=RANGE and abs(xy[1]-lat)<=RANGE
                     and target.distance(Point(xy))<=RANGE]
        require(neighbors, 'Missing reference from its own neighborhood')
        outside = sum(kind!='0' or not g.contains(Point(xy)) for xy,kind in neighbors)
        if outside:
            reasons[role+'_competing_heat']+=1
        a,b = window(rec)
        item = dict(object_id=rec['objectid'],id=rec['label'],role=role,
                    year=year,line=line,polar=stamp.isoformat(),confidence=conf,phase=phase,
                    slot=slot.isoformat(),satellite=tas.version(slot),segment=tas.nsw.segment_number(lat,lon),
                    lat=lat,lon=lon,pixel=list(pixel),center_inside=g.contains(Point(*reversed(center))),
                    radius_m=radius,start=a.isoformat(),end=b.isoformat(),reference_points=len(items))
        if outside:
            interference.append(dict(item,outside=outside))
        else:
            cases.append(item)
    all_rows = cases+interference
    require(len({clean(c['id']) for c in all_rows})==len(all_rows)==len({(c['year'],c['line']) for c in all_rows})
            ==len({(c['slot'],*c['pixel']) for c in all_rows}),'Repeated case, reference or pixel')
    print('screen',len(rows),eligible_count,len(old),dict(reasons),flush=True)
    print('retained',Counter((c['role'],c['year']) for c in cases),flush=True)
    return dict(catalog=CATALOG, polar=tas.nsw.INPUTS, program=digest(Path(__file__).read_bytes()),
                prior=digest('\n'.join(t.isoformat() for t in sorted(old)).encode()),
                count=len(rows),eligible_count=eligible_count,reasons=reasons,cases=cases,
                interference=interference,**OFFLINE)


if __name__=='__main__':
    os.umask(0o077)
    root,out = map(Path,sys.argv[1:])
    directory(out)
    result = choose(list(records(out/'州火场登记')),root)
    publish(out/'reference.json',result)
    print('reference',digest((out/'reference.json').read_bytes()))
