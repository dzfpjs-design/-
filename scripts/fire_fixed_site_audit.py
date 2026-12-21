"""Retrospective AHI recheck at recurrent VIIRS sites. No workspace or network access."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import UTC, datetime, timedelta
import json
from multiprocessing import get_context
import os
from pathlib import Path
from struct import error as StructError, unpack_from
import sys

from generic_agents import fire_hsd as hsd, fire_thermal as heat
from scripts import fire_nsw_archive as archive, fire_nsw_events as events, fire_overpass_clock as clock
from scripts.fire_nsw_archive import require
from scripts.fire_occurrence_source import digest, publish, verified_json


OFFLINE = dict(training=False, field_evidence=False, acceptance=False)
PINS = dict(development='4dc434c8b40149ea7416b1180551be96448da22ebca6daec20264557d9e1762b',
            later='881c15f905a5b908e5bc07ca0b781039fc3776f1ea7618aa4007e974fc22fec5',
            handover=clock.h08.SCANS)
POLICY = dict(history=2023, days=2, years=[2024,2025], region=[140,-40,160,-20],
              near_minutes=2, near_pixels=1, radius_m=10, cadence_s=[540,660],
              history_location='first type 2 in archive order', target_types=[0,2],
              confidence='all; preserve nominal and high counts separately',
              reference='distinct pixel and UTC minute', skew_s=[-300,360],
              tie='nearest worst-band offset to minute midpoint then earlier slot',
              prior='immediately preceding slot on the same satellite only')


def programs():
    modules = (hsd, heat, clock, clock.study, clock.h08, events, archive, clock.study.archive)
    return {p.name:digest(p.read_bytes()) for p in [Path(__file__),*(Path(m.__file__) for m in modules)]}


def positions(root, pins, year):
    path = events.check_source(root/'sources',pins,*archive.source(year))
    with path.open(encoding='ascii',newline='') as inp:
        rows = csv.reader(inp)
        require(next(rows)==events.FIELDS,'VIIRS schema mismatch')
        for row in rows:
            lat,lon = map(float,row[:2])
            if not (-40<=lat<=-20 and 140<=lon<=160 and row[14] in ('0','2')):
                continue
            require(row[7:9]==['N','VIIRS'] and row[9] in ('l','n','h'),'Unexpected sensor or confidence')
            t = datetime.strptime(row[5]+row[6].zfill(4),'%Y-%m-%d%H%M').replace(tzinfo=UTC)
            require(t.year==year,'Unexpected reference year')
            yield hsd._pixel(lat,lon),t,int(row[14]),row[9],(lat,lon)


def sites(rows):
    history,fire = defaultdict(set),defaultdict(set)
    locations = {}
    for pixel,t,kind,confidence,point in rows:
        if kind==2:
            history[pixel].add(t.date())
            locations.setdefault(pixel,point)
        elif kind==0:
            fire[pixel].add(t.date())
    return {p:dict(prior_days=len(days),prior_fire_days=len(fire[p]),location=locations[p])
            for p,days in history.items() if len(days)>=POLICY['days'] and
            (p[1]-1)//550+1 in (8,9) and 10<=(p[1]-1)%550<540}


def opportunities(registry, rows):
    cells = defaultdict(Counter)
    margin = POLICY['near_pixels']
    nearby = {(x+i,y+j) for x,y in registry for i in range(-margin,margin+1)
              for j in range(-margin,margin+1)}
    for pixel,t,kind,confidence,_ in rows:
        if pixel in nearby and (kind==0 or pixel in registry):
            cells[pixel,t][kind,confidence] += 1
    result = []
    for ((x,y),t),counts in sorted(cells.items()):
        if (x,y) not in registry:
            continue
        static = sum(v for (kind,_),v in counts.items() if kind==2)
        zero = sum(v for (kind,_),v in counts.items() if kind==0)
        neighbors = Counter()
        for i,j in nearby:
            if max(abs(i-x),abs(j-y))>margin:
                continue
            span = POLICY['near_minutes']
            for k in range(-span,span+1):
                near = cells.get(((i,j),t+timedelta(minutes=k)),{})
                for (kind,conf),value in near.items():
                    if kind==0:
                        neighbors['fire'] += value
                        neighbors['nominal_high'] += value*(conf in ('n','h'))
        result.append(dict(pixel=(x,y),polar=t.isoformat(),type2=static,type0=zero,
                           type2_nh=sum(counts[2,k] for k in ('n','h')),near_type0=neighbors['fire'],
                           near_type0_nh=neighbors['nominal_high'],**registry[x,y]))
    return result


def catalog(root):
    """Closed set of previously scored NSW files, including the separately pinned H08 handover."""
    parts = {k:clock.study.archive.checked_files(root,k,PINS[k]) for k in ('development','later')}
    parts['handover'] = clock.h08.checked(root/'handover',clock.h08.requests(clock.h08.plan(root)))
    scans = {}
    for part,pins in parts.items():
        for key,value in pins.items():
            if not value or '_B07_' not in key:
                continue
            other = key.replace('_B07_','_B13_')
            if not pins.get(other):
                continue
            fields = key.split('_')
            slot = datetime.strptime(fields[2]+fields[3],'%Y%m%d%H%M').replace(tzinfo=UTC)
            satellite = 'Himawari-'+fields[1][-1]
            segment = int(fields[7][1:3])
            if slot.year not in POLICY['years']:
                continue
            identity = (satellite,segment,slot)
            bands = [(key,value),(other,pins[other])]
            if identity in scans:
                require(scans[identity]['bands']==bands,'Conflicting archives')
                continue
            scans[identity] = dict(satellite=satellite,segment=segment,slot=slot.isoformat(),
                                   part=part,bands=bands)
    return scans


def plan(root):
    sources = verified_json(root/'sources.json',events.INPUTS)
    registry = sites(positions(root,sources,POLICY['history']))
    records = opportunities(registry,(r for year in POLICY['years'] for r in positions(root,sources,year)))
    scans = catalog(root)
    ordered = sorted(scans)
    index = {key:i for i,key in enumerate(ordered)}
    for (sat,segment,t),scan in scans.items():
        scan['previous'] = index.get((sat,segment,t-clock.STEP))
    for ref in records:
        t = clock.parse(ref['polar'])
        segment = (ref['pixel'][1]-1)//550+1
        # Admit every scan whose ten-minute interval can intersect the allowed
        # band-clock window. Do not choose a frame by temperature or quality.
        ref['options'] = [i for i,(_,seg,slot) in enumerate(ordered) if seg==segment and
                          slot<=t+timedelta(seconds=360) and slot+clock.STEP>t-timedelta(seconds=300)]
    return dict(policy=POLICY,inputs=events.INPUTS,archives=PINS,code=programs(),
                sites=len(registry),records=records,scans=[scans[k] for k in ordered],**OFFLINE)


def blobs(root,scan):
    for name,pin in scan['bands']:
        path = root/scan['part']/name
        require(path.resolve()==path.absolute() and 0<path.stat().st_size<=hsd.MAX_COMPRESSED_BYTES,
                'Invalid band path')
        raw = path.read_bytes()
        require(digest(raw)==pin,'Band content changed')
        yield raw


def header_times(raw, scan, lines):
    blocks,_ = hsd._blocks(hsd._expand(raw))
    meta = unpack_from('<HB16s16s4s2sHddd',blocks[1])
    start,end = meta[-3:-1]
    first = 1+(scan['segment']-1)*550
    require(meta[2].rstrip(b'\0 ').decode()==scan['satellite'] and
            unpack_from('<BBH',blocks[7])==(10,scan['segment'],first),'Wrong product')
    return {y:hsd._clock(blocks[9],first,y,start,end).isoformat() for y in lines}


def line_times(args):
    root,i,scan,lines = args
    a,b = [header_times(raw,scan,lines) for raw in blobs(root,scan)]
    slot = clock.parse(scan['slot'])
    return i,{line:clock.clocks(dict(observed_at=a[line],observed13_at=b[line]),slot) for line in lines}


def choose(stamp, candidates):
    accept = []
    for i,pair in candidates:
        if clock.choose(stamp,pair,None):
            center = clock.parse(stamp)+timedelta(seconds=30)
            accept.append((max(abs(clock.parse(t)-center) for t in pair),min(map(clock.parse,pair)),i))
    return min(accept)[-1] if accept else None


def select(root, data):
    tasks = defaultdict(set)
    scans = data['scans']
    for ref in data['records']:
        for i in ref['options']:
            tasks[i].add(ref['pixel'][1])
            if scans[i]['previous'] is not None:
                tasks[scans[i]['previous']].add(ref['pixel'][1])
    with ProcessPoolExecutor(3,mp_context=get_context('spawn')) as pool:
        times = dict(pool.map(line_times,[(root,i,scans[i],lines) for i,lines in sorted(tasks.items())]))
    choices = []
    for n,ref in enumerate(data['records']):
        y = ref['pixel'][1]
        i = choose(ref['polar'],[(j,times[j][y]) for j in ref['options']])
        if i is None:
            continue
        prev = scans[i]['previous']
        choices.append(dict(record=n,scan=i,clock=times[i][y],prior_clock=times[prev][y] if prev is not None else None))
    return choices


def paired(a,b):
    return bool(clock.study.eligible(a) and clock.study.eligible(b) and a['pixel']==b['pixel']
                and a['daylight']==b['daylight'] and all(
                    540 <= (clock.parse(a[k])-clock.parse(b[k])).total_seconds() <= 660
                    for k in clock.CLOCKS))


def evaluate(sample,point):
    """Compare the same calibrated frame with and without hypothetical prior registration."""
    baseline, = heat.assess_series([sample])
    known = heat.FixedHeatSource(*point,POLICY['radius_m'])
    overlap, = heat.assess_series([sample],fixed_sources=[known])
    require(overlap['anomaly'] is None and overlap['consecutive']==0 and overlap['needs_observation'],
            'A historical site cannot cast a vote or clear a fire')
    raw = dict(pixel=list(sample.pixel),observed13_at=sample.observed13_at.isoformat(),**baseline)
    review = heat.fixed_overlap_review(heat.attributes(overlap),sample.observed_at)
    return dict(raw=raw,quality=overlap['quality'],review=review)


def frame(raw, scan, pixel, times, point):
    try:
        sample = hsd.thermal_sample(*raw,clock.parse(scan['slot']),scan['satellite'],*hsd._coordinates(*pixel))
    except hsd.SolarInterference:
        return dict(raw=dict(quality='solar_interference'),quality='solar_interference',review=None)
    except (hsd.HSDValidationError,StructError,ArithmeticError) as exc:
        # Keep the selected time and exclude unsupported products from both denominators.
        # Digest/identity mismatches outside the HSD decoder remain fatal.
        return dict(raw=dict(quality='invalid',reason=str(exc)),quality='invalid',review=None)
    require(list(sample.pixel)==pixel and [sample.observed_at.isoformat(),sample.observed13_at.isoformat()]==times,
            'Changed target or line time')
    return evaluate(sample,point)


def score_scan(job):
    root,scan,before,items = job
    raw = list(blobs(root,scan))
    prev = list(blobs(root,before)) if before else None
    rows = []
    for entry in items:
        point,pixel = entry['location'],entry['pixel']
        current = frame(raw,scan,pixel,entry['clock'],point)
        old = frame(prev,before,pixel,entry['prior_clock'],point) if prev else None
        a,b = current['raw'],old['raw'] if old else {}
        ok = paired(a,b)
        alert = clock.study.screen(a,b if ok else {})
        repeat = alert['repeat'] if ok or alert['primary'] else None
        rows.append(dict(**entry,current=current,previous=old,paired=ok,primary=alert['primary'],repeat=repeat))
    return rows


def group(data,selected):
    # Several polar minutes can match one exposure. Keep one camera-independent
    # target and combine every proximity warning rather than selecting a label.
    groups = defaultdict(list)
    for item in selected:
        ref = data['records'][item['record']]
        groups[item['scan'],tuple(ref['pixel'])].append((item,ref))
    batches = defaultdict(list)
    for (i,pixel),members in sorted(groups.items()):
        entry,ref = members[0]
        require(all(r['clock']==entry['clock'] and r['prior_clock']==entry['prior_clock']
                    and p['location']==ref['location'] for r,p in members),'Mixed cell')
        features = {k:any(p[k] for _,p in members)
                    for k in ('type0','type2','type2_nh','near_type0','near_type0_nh')}
        risk = ('both' if features['type0'] and features['type2'] else 'type0_only' if features['type0']
                else 'type2_near_fire' if features['near_type0'] else 'type2')
        batches[i].append(dict(scan=i,pixel=list(pixel),clock=entry['clock'],prior_clock=entry['prior_clock'],
                               records=[r['record'] for r,_ in members],location=ref['location'],
                               prior_fire_days=ref['prior_fire_days'],risk=risk,**features))
    return batches


def summarize(rows):
    totals = defaultdict(Counter)
    flagged = defaultdict(set)
    for r in rows:
        current = r['current']
        raw = current['raw']
        tags = ['all',r['risk'],raw.get('daylight','unknown'),current['quality'],
                'prior_mixed' if r['prior_fire_days'] else 'prior_no_type0']
        if r['type2']:
            tags.append('with_type2')
        if r['type2_nh']:
            tags.append('nominal_or_high_type2')
        if r['near_type0_nh']:
            tags.append('near_nominal_or_high_type0')
        if r['near_type0']:
            tags.append('any_near_type0')
        counts = dict(cells=1,background=bool(raw.get('background_count')),
                      eligible=r['primary'] is not None,paired=r['paired'],
                      primary=r['primary'] is True,repeat=r['repeat'] is True,
                      repeat_unknown=r['repeat'] is None,review=current['review'] is True,
                      review_unknown=current['review'] is None)
        for key in tags:
            totals[key].update({name:int(value) for name,value in counts.items()})
            if r['repeat']:
                flagged[key].add(tuple(r['pixel']))
    return {k:dict(v,repeat_sites=len(flagged[k])) for k,v in totals.items()}


def seal(rows):
    return digest(json.dumps(rows,sort_keys=True,allow_nan=False,separators=(',',':')).encode())


def run(root, out, data, selected, pin):
    batches = group(data,selected)
    scans = data['scans']
    path = archive.directory(out/('scores-'+pin[:16]))
    jobs = {}
    for i,items in sorted(batches.items()):
        previous = scans[i]['previous']
        jobs[i] = root,scans[i],scans[previous] if previous is not None else None,items
    with ProcessPoolExecutor(3,mp_context=get_context('spawn')) as pool:
        todo = {i:pool.submit(score_scan,job) for i,job in jobs.items() if not (path/f'{i}.json').exists()}
        for n,(i,future) in enumerate(todo.items(),1):
            records = future.result()
            publish(path/f'{i}.json',dict(clock=pin,scan=i,rows=records,content=seal(records),**OFFLINE))
            if n%25==0:
                print(n,len(todo),flush=True)
    rows,files = [],{}
    for i,job in jobs.items():
        file = path/f'{i}.json'
        require(not file.is_symlink(),'Unexpected linked checkpoint')
        raw = file.read_bytes()
        packet = json.loads(raw)
        require(packet['clock']==pin and packet['scan']==i and packet['content']==seal(packet['rows'])
                and all(packet[k] is False for k in OFFLINE) and
                all(all(row[k]==v for k,v in item.items())
                    for item,row in zip(job[-1],packet['rows'],strict=True)),'Stale checkpoint')
        files[file.name] = digest(raw)
        rows.extend(packet['rows'])
    return dict(clock=pin,scans=len(batches),sites=len({tuple(r['pixel']) for r in rows}),
                exposures=len(rows),summary=summarize(rows),files=files,**OFFLINE)


def main(stage,source,output,*pins):
    os.umask(0o077)
    root = Path(source).absolute()
    out = archive.directory(Path(output).absolute())
    require(root.resolve()==root and out.resolve()==out and not out.is_relative_to(root),'Separate archive required')
    require(stage in ('plan','clocks','review') and len(pins)==('plan','clocks','review').index(stage),
            'Expected plan, clocks or review and prior digests')
    if stage=='plan':
        result = plan(root)
        print(result['sites'],len(result['records']),sum(bool(x['options']) for x in result['records']))
    else:
        data = verified_json(out/'plan.json',pins[0])
        require(data['code']==programs() and data['policy']==POLICY and data['archives']==PINS
                and all(data[k] is False for k in OFFLINE),'Plan changed')
        if stage=='clocks':
            selected = select(root,data)
            result = dict(plan=pins[0],selected=selected,**OFFLINE)
            print(len(selected),'aligned polar minutes')
        else:
            times = verified_json(out/'clocks.json',pins[1])
            require(times['plan']==pins[0] and all(times[k] is False for k in OFFLINE),'Clock plan changed')
            result = run(root,out,data,times['selected'],pins[1])
            print(result['summary'].get('all'))
    target = out/(stage+'.json')
    publish(target,result)
    print(stage,digest(target.read_bytes()),flush=True)


if __name__=='__main__':
    main(*sys.argv[1:])
