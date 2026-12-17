"""Cross-check archive metadata with official fire reports. Never creates live evidence."""
import argparse
from collections import Counter, defaultdict
import json
import math
import os
from pathlib import Path
import re
import unicodedata

from scripts.fire_corpus import sha
from scripts.fire_pair_data import freeze

MAP = 'https://www.hpwren.ucsd.edu/cameras/sites.js'
TWO_HOURS = 7200
SIX_HOURS = 21600


def canonical(name):
    text = unicodedata.normalize('NFKD', name or '').casefold()
    text = re.sub('[^a-z0-9]', '', text)
    text = text.removesuffix('fire')
    if len(text)<3 or text.isdigit() or text in {'wildland','wild','vegetation','unknown','unnamed'}:
        return None
    return text


def distance_bearing(a, b):
    """Great-circle distance and initial true bearing from camera to mapped point."""
    lat, lon, other, meridian = map(math.radians, (*a, *b))
    dx = math.cos(other)*math.sin(meridian-lon)
    dy = math.cos(lat)*math.sin(other)-math.sin(lat)*math.cos(other)*math.cos(meridian-lon)
    z = math.sin(lat)*math.sin(other)+math.cos(lat)*math.cos(other)*math.cos(meridian-lon)
    return (6371.0088*math.atan2(math.hypot(dx,dy),z), math.degrees(math.atan2(dx,dy))%360)


def position(lat, lon):
    if (isinstance(lat, (int,float)) and isinstance(lon,(int,float))
            and 30<=lat<=43 and -126<=lon<=-112):
        return lat,lon
    return None


def geometry(cam, incident):
    loc = position(cam.get('latitude'), cam.get('longitude'))
    origin = position(incident.get('InitialLatitude'),incident.get('InitialLongitude'))
    mapped = position(incident.get('mapLatitude'),incident.get('mapLongitude'))
    reference = origin or mapped
    result = dict(distance_km=None, offset_deg=None, inconsistent=False, within=False)
    if not loc or not reference:
        return result
    if origin and mapped and distance_bearing(origin,mapped)[0] > 5:
        result['inconsistent'] = True
    distance, angle = distance_bearing(loc,reference)
    result['distance_km'] = round(distance, 2)
    if cam.get('match')!='published_view' or cam.get('azimuth_deg') is None:
        return result
    fov = cam.get('horizontal_view_deg')
    if not isinstance(fov,(int,float)) or not 0<fov<=180:
        return result
    delta = abs((angle-cam['azimuth_deg']+180)%360-180)
    result.update(offset_deg=round(delta,2), within=.1<=distance<=80 and delta<=fov/2)
    return result


def comparison(r, incident, cam, ids):
    geo = geometry(cam, incident)
    name = canonical(r['fire'][9:])
    dt = incident['FireDiscoveryDateTime']/1000-r['onset']
    same = bool(name and name==canonical(incident['IncidentName']))
    single = bool(incident['UniqueFireIdentifier'] and ids[incident['UniqueFireIdentifier']]==1
                  and not incident['CpxID'])
    return dict(irwin=incident['IrwinID'], agency_id=incident['UniqueFireIdentifier'],
                name=incident['IncidentName'], seconds=dt, same_name=same, unique=single,
                candidate=geo['within'] and abs(dt)<=TWO_HOURS and not geo['inconsistent'],
                **geo)


def resolve(views, incidents, cameras):
    index = defaultdict(list)
    ids = Counter()
    seen = set()
    for item in incidents:
        if not (item['IsValid']==1 and item['IncidentTypeCategory']=='WF' and item['POOState']=='US-CA'):
            continue
        if not item['IrwinID'] or item['IrwinID'] in seen:
            raise ValueError('Missing or repeated IRWIN identifier')
        seen.add(item['IrwinID'])
        ids[item['UniqueFireIdentifier']] += 1
        index[int(item['FireDiscoveryDateTime']/1000)//86400].append(item)
    results = []
    for view in views:
        camera = cameras[view['view']]
        day = view['onset']//86400
        near = [comparison(view,incident,camera,ids)
                for i in (day-1,day,day+1) for incident in index[i]
                if abs(incident['FireDiscoveryDateTime']/1000-view['onset'])<=SIX_HOURS]
        named = [p for p in near if p['same_name']]
        aligned = [p for p in near if p['candidate']]
        sid = None
        if len(named)>1:
            state = 'multiple_names'
        elif named and named[0]['candidate'] and named[0]['unique']:
            state = 'consistent'
            sid = named[0]['irwin']
        elif named:
            state = 'name_needs_review'
        elif camera['match']!='published_view' or camera.get('azimuth_deg') is None:
            state = 'no_view'
        elif aligned:
            state = 'direction_only'
        else:
            state = 'no_link'
        results.append(dict(**view, status=state, linked=sid, minutes_checked=360,
            public_view=camera['match'], potential=[p for p in near if p['same_name'] or p['candidate']]))
    counts = Counter(r['linked'] for r in results if r['linked'])
    for result in results:
        if result['linked'] and counts[result['linked']]>1:
            result.update(status='shared_incident',linked=None)
    return results


def read(path):
    return json.loads(path.read_bytes())


def run(archive, geo):
    views, incidents = read(archive/'views.json'), read(archive/'wfigs.json')
    identity = read(archive/'identity.json')
    for name in ('views.json','wfigs.json'):
        if sha((archive/name).read_bytes()) != identity[name]:
            raise ValueError('Changed incident records')
    source = read(geo)
    if source['source']!=MAP:
        raise ValueError('Use HPWREN public map fields')
    cameras = source['by_view']
    results = resolve(views, incidents, cameras)
    if len({r['group'] for r in results}) != len(views):
        raise ValueError('Overlapping observation')
    totals = {split:dict(Counter(r['status'] for r in results if r['split']==split))
              for split in sorted({r['split'] for r in results})}
    record = dict(identity=identity, geometry=sha(geo.read_bytes()), totals=totals, views=results)
    freeze(archive/'crosscheck.json',record)
    print('states',dict(Counter(r['status'] for r in results)))
    for split, detail in totals.items():
        print(split,detail)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('geo',type=Path)
    run(**vars(parser.parse_args()))
