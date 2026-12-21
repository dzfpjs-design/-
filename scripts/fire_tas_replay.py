"""Out-of-region replay. Pin exposure slots and the original rules before opening imagery."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys

from generic_agents import fire_hsd
from scripts import fire_nsw_compare as study, fire_nsw_handover as backup
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json


def handover(slot):
    return backup.START <= slot < backup.END


def sources(slot,segment):
    method = backup.band_file if handover(slot) else study.archive.band_file
    return dict(method(slot,band,segment) for band in (7,13))


def plan(cases):
    keys,urls,labels = {},{},{}
    require(cases and len({c['id'] for c in cases})==len(cases) and
            len({c['object_id'] for c in cases})==len(cases),'Repeated fire')
    for c in cases:
        slot = datetime.fromisoformat(c['slot'])
        require(c['role']=='wildfire' and slot.utcoffset()==timedelta(0) and slot.minute%10==0
                and slot.second==slot.microsecond==0 and 2023<=slot.year<=2025,'Invalid timestamp or role')
        for offset in study.archive.OFFSETS:
            when = slot+timedelta(minutes=offset)
            urls.update(sources(when,c['segment']))
        for tag,loc in [('wildfire',c),('control',c.get('control'))]:
            if loc is None:
                continue
            x,y = loc['pixel']
            point = fire_hsd._coordinates(x,y)
            require(fire_hsd._pixel(*point)==(x,y)==fire_hsd._pixel(loc['lat'],loc['lon'])
                    and fire_hsd.segment_number(*point)==c['segment']==9
                    and y==c['pixel'][1], 'Mismatched location')
            key = digest(f'{slot.isoformat()}/{x}/{y}'.encode())
            require(key not in keys,'Repeated pixel')
            keys[key] = (slot,point)
            labels[key] = dict(tag=tag,event=c['id'],season=c['season'],polar=c['polar'],slot=c['slot'])
    return keys,urls,labels


def freeze(root,cohort):
    items = verified_json(root/'plan.json',cohort)
    require(items['acceptance'] is False and items['field_evidence'] is False,'Unexpected source')
    keys,urls,labels = plan(items['cases'])
    rules = dict(source=cohort, rules=study.rules(), files=urls,
                 program=digest(Path(__file__).read_bytes()), h08=digest(Path(backup.__file__).read_bytes()),
                 points=sorted(keys), field_evidence=False, acceptance=False)
    publish(root/'protocol.json',rules)
    return keys,urls,labels,digest((root/'protocol.json').read_bytes())


def checked(folder,urls,manifest):
    pins = verified_json(folder/'scans.json',manifest)
    require(pins.keys()==urls.keys(), 'Unplanned or missing segment')
    for name,url in urls.items():
        image,meta = folder/name,folder/(name+'.source')
        require(not image.is_symlink() and not meta.is_symlink(), 'Linked source')
        if pins[name] is None:
            require(not image.exists() and not meta.exists(), 'Replacement scene')
            continue
        require(json.loads(meta.read_bytes())==dict(url=url,sha256=pins[name],size=image.stat().st_size)
                and 0<image.stat().st_size<=fire_hsd.MAX_COMPRESSED_BYTES and
                digest(image.read_bytes())==pins[name], 'Changed scene')
    return pins


def sample(args):
    # No names, ground truth, FRP, classifications, or results from neighbouring cells.
    folder,key,(slot,point),pins = args
    frames = []
    for offset in study.archive.OFFSETS:
        time = slot+timedelta(minutes=offset)
        if handover(time):
            row = backup.frame(folder,pins,time,point)
            row.pop('grid',None)
        else:
            row = study.service.score(folder,time,*point)
        if row['pixel'] is not None:
            require(tuple(row['pixel'])==fire_hsd._pixel(*point),'Moved pixel')
        frames.append(row)
    prior,current = frames
    return dict(key=key, current=current, previous=prior, decisions=study.screen(current,prior))


def predict(root,points,urls,protocol,manifest):
    folder = root/'scans'
    pins = checked(folder,urls,manifest)
    cache = directory(root/('points-'+digest((protocol+manifest).encode())[:18]))
    todo = [(folder,k,points[k],pins) for k in sorted(points) if not (cache/k).exists()]
    with ProcessPoolExecutor(4) as pool:
        for row in pool.map(sample,todo):
            publish(cache/row['key'],row)
    rows = {}
    for key in sorted(points):
        row = json.loads((cache/key).read_bytes())
        require(key==row['key'] and study.screen(row['current'],row['previous'])==row['decisions'],
                'Changed decision')
        slot,point = points[key]
        for name,offset in zip(('previous','current'),study.archive.OFFSETS,strict=True):
            data = row[name]
            if data['pixel'] is not None:
                require(tuple(data['pixel'])==fire_hsd._pixel(*point) and
                        all(0<=(datetime.fromisoformat(data[t])-slot-timedelta(minutes=offset)).total_seconds()<600
                            for t in ('observed_at','observed13_at')),'Mismatched scan')
        rows[key] = row
    checked(folder,urls,manifest)
    publish(root/'predictions.json',dict(protocol=protocol,manifest=manifest,rows=rows))
    return digest((root/'predictions.json').read_bytes())


def outcome(meta,row):
    current,prior = row['current'],row['previous']
    slot = datetime.fromisoformat(meta['slot'])
    timing = study.aligned(meta['polar'],current)
    status = 'time_mismatch' if current.get('observed_at') and not timing else current['quality']
    usable = study.eligible(current) and timing
    valid = usable and study.eligible(prior) and current['pixel']==prior['pixel']
    same = valid and current['daylight']==prior['daylight']
    paired = same and 540 <= (datetime.fromisoformat(current['observed_at'])-
                              datetime.fromisoformat(prior['observed_at'])).total_seconds() <= 660
    decisions = study.screen(current,prior)
    require(decisions==row['decisions'],'Changed prediction')
    return dict(**meta, key=row['key'], satellite='Himawari-8' if handover(slot) else 'Himawari-9',
                quality=status, eligible=usable, paired=bool(paired), light=current.get('daylight'),
                delay=study.line_clock(current,meta['polar']), as_of=study.preceding(prior,current,meta['polar']),
                **(decisions if usable else dict.fromkeys(study.RULES)))


def summarize(rows):
    groups = {}
    for tag in ('wildfire','control'):
        group = [r for r in rows if r['tag']==tag]
        counts = dict(all=study.count(group))
        for light in ('day','night'):
            counts[light] = study.count([r for r in group if r['light']==light])
        counts['usable'] = study.count([r for r in group if r['quality']=='usable'])
        counts['paired'] = study.count([r for r in group if r['paired']])
        counts['sources'] = dict(Counter(r['satellite'] for r in group))
        known = [r['as_of'] for r in group if r['as_of']['eligible']]
        counts['by_minute_start'] = dict(available=len(known), primary=sum(k['primary'] is True for k in known))
        groups[tag] = counts
    return groups


def run(root,cohort,action,*pins):
    points,urls,labels,protocol = freeze(root,cohort)
    if action=='plan':
        print('protocol',protocol,'points',len(points),'segments',len(urls))
        return
    require(pins and pins[0]==protocol,'Protocol changed')
    if action=='fetch':
        folder = directory(root/'scans')
        proof = backup.acquire(folder,urls)
        files = checked(folder,urls,proof)
        print('manifest',proof,'missing',sum(v is None for v in files.values()))
    elif action=='predict':
        print('predictions',predict(root,points,urls,protocol,pins[1]))
    elif action=='score':
        checked(root/'scans',urls,pins[1])
        result = verified_json(root/'predictions.json',pins[2])
        require((result['protocol'],result['manifest'])==tuple(pins[:2]) and result['rows'].keys()==labels.keys(),
                'Unpaired predictions')
        rows = []
        for k,meta in sorted(labels.items()):
            require(k==result['rows'][k]['key'],'Swapped location')
            rows.append(outcome(meta,result['rows'][k]))
        publish(root/'comparison.json',dict(predictions=pins[2], summary=summarize(rows), rows=rows,
                                             acceptance=False, field_evidence=False))
        print('comparison',digest((root/'comparison.json').read_bytes()))
    else:
        raise ValueError('Unknown stage')


if __name__=='__main__':
    os.umask(0o077)
    run(directory(sys.argv[1]),*sys.argv[2:])
