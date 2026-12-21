"""Offline, read-only exploration of the two geographically separate evidence collections."""
from collections import defaultdict
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote

from scripts import fire_cite_incidents as cameras, fire_tas_surface as site, fire_tas_controls as controls
from scripts.fire_nsw_archive import require
from scripts.fire_occurrence_source import digest, verified_json

CAMERAS = 'f474a6d3b089d52b6f22dd206a8e63fbc2d464715e621b046fc499c9497fe326'
SURFACE = '52343ea87c92c043bb3f09aa304504b19baaf6e6e6a2c225806a22fd35839fbc'
LAND = 'dd86b582afb46100562f8d2e37bf2a037a7a7e405e38b4e240a51ed4d835a8c1'


def photographs(raw,folder):
    records = verified_json(folder/'camera.json',CAMERAS)
    keys = verified_json(folder/'joins.json',records['joins'])
    times,images,_ = cameras.cite.validate_sources(raw)
    events = defaultdict(list)
    for k,row in records['views'].items():
        if not row['event']:
            continue
        coords = keys['views'][row['name']]
        require(coords['id']==row['event'],'Incorrect camera identity')
        by_time = {r['epoch']:f for r,f in zip(times[k]['frames'],images[k]['frames'],strict=True)}

        def ref(t):
            if t is None:
                return None
            info = by_time[t]
            cameras.boxes.read(raw,dict(file=info['file'],sha=info['sha256']))
            path = raw/'frames'/info['file']
            return dict(time=cameras.cr.utc(t).isoformat(),url=quote(os.path.relpath(path,folder)))

        events[row['event']].append(dict(name=row['camera'],previous=ref(row['L']),visible=ref(row['R']),
            issues=coords['issues'],km=coords['geometry']['distance_km'],
            first={m:ref(v) for m,v in row['first'].items()}))
    items = []
    for key,lines in events.items():
        agency = keys['registries'][key]
        items.append(dict(name=agency['name'],day=agency['event'][:8],shared=agency['irwin_match'],
                          conflict=bool(agency['issues']),lines=sorted(lines,key=lambda item:item['visible']['time'])))
    return sorted(items,key=lambda r:(r['conflict'],-len(r['lines']),r['day']))


def grid(directory,slot,point,pins,current):
    if current['pixel'] is None:
        return None
    x,y = current['pixel']
    paths = site.tas.sources(slot,site.tas.fire_hsd.segment_number(*point))
    blobs = []
    for name in paths:
        raw = (directory/name).read_bytes()
        require(digest(raw)==pins[name],'Changed thermal source')
        blobs.append(raw)
    satellite = 'Himawari-8' if site.tas.handover(slot) else 'Himawari-9'
    sample = site.tas.fire_hsd.thermal_sample(*blobs,slot,satellite,*point)
    require(sample.pixel==(x,y) and sample.observed13_at.isoformat()==current['observed13_at'],
            'Wrong scene')
    values = []
    for j in range(y-10,y+11):
        for i in range(x-10,x+11):
            cell = sample.grid.get((i,j))
            values.append(None if not cell else [round(v,2) for v in cell])
    require(values[220] and abs(values[220][0]-current['bt07_k'])<.01 and
            abs(values[220][1]-current['bt13_k'])<.01,'Different central pixel')
    return dict(values=values,time=current['observed_at'])


def observations(folder):
    context = verified_json(folder/'历史地表/verification.json',SURFACE)['records']
    land = verified_json(folder/'陆地对照/controls.json',LAND)['panels']
    cases = []
    for group,(dirname,source,score) in enumerate(zip(('塔州极轨','塔州同次'),controls.COHORTS,
                                                        site.cloud.RESULTS,strict=True)):
        data = folder/dirname
        panel = verified_json(data/'plan.json',source)
        result = verified_json(data/'comparison.json',score)
        indices = verified_json(data/'predictions.json',result['predictions'])
        recipe = verified_json(data/'protocol.json',indices['protocol'])
        pins = site.tas.checked(data/'scans',recipe['files'],indices['manifest'])
        for item in panel['cases']:
            row, = [r for r in result['rows'] if r['tag']=='wildfire' and r['event']==item['id']]
            control = next((r for r in land[group]['rows'] if r['event']==row['event']),None)
            new = context[row['key']]
            raw = indices['rows'][row['key']]
            point = site.tas.fire_hsd._coordinates(*item['pixel'])
            slot = datetime.fromisoformat(row['slot'])
            frames = [grid(data/'scans',slot+timedelta(minutes=offset),point,pins,raw[tag])
                      for tag,offset in [('previous',-10),('current',0)]]
            cases.append(dict(name=item['name'],panel=group,light=row['light'],date=row['polar'],
                center=item['center_inside'],mask=new['mask'],wet=new['center']['water'],delays=row['delay'],
                satellite=row['satellite'],frames=frames,quality=row['quality'],eligible=row['eligible'],
                primary=row['primary'],repeat=row['repeat'],adjusted=new['after']['repeat'] if row['eligible'] else None,
                control='absent' if control is None else control['repeat']))
    return sorted(cases,key=lambda e:(e['repeat'] is not True,e['adjusted'] is not True,e['date']))


def run(raw,folder):
    page = Path(__file__).with_suffix('.html').read_text()
    data = dict(cameras=photographs(raw,folder),satellites=observations(folder))
    payload = json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    require(page.count('__SOURCE__')==1 and not folder.stat().st_mode&0o077,'Private local report required')
    report = (folder/'火场与观测核对.html')
    content = page.replace('__SOURCE__',payload).encode()
    if report.exists():
        require(not report.is_symlink() and report.read_bytes()==content,'Existing review differs')
    else:
        with report.open('xb') as out:
            out.write(content)
    print(len(data['cameras']),len(data['satellites']),digest(content))


if __name__=='__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]),Path(sys.argv[2]))
