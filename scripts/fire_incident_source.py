"""Acquire only historical California wildfire records for the fixed HPWREN archive."""
import argparse
from datetime import datetime, timezone, timedelta, date
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlencode

from scripts.fire_corpus import sha, save, verify
from scripts.fire_pair_data import LABELS, freeze

SERVICE = ('https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/'
           'WFIGS_Incident_Locations/FeatureServer/0/query')
FIELDS = ('OBJECTID,IncidentName,UniqueFireIdentifier,IrwinID,FireDiscoveryDateTime,'
          'InitialLatitude,InitialLongitude,IncidentTypeCategory,IsValid,CpxID,'
          'POOState,POOCounty,IncidentSize,FireOutDateTime')
DAY = timedelta(days=1)


def observations(root):
    name = 'anshumand-mislabeled_fires.txt'
    raw = (root/'labels'/name).read_bytes()
    if sha(raw) != LABELS[name]:
        raise ValueError('Unrecognized corrections')
    excluded = set(raw.decode().split())
    groups = {}
    for split in ('manifest', 'development', 'holdout'):
        for r in verify(root, split):
            if r['origin']!='hpwren' or r['group'] in excluded:
                continue
            group = r['group']
            data = dict(group=group, site=r['site'], view=r['view'], onset=r['onset'],
                        fire=r['fire_id'], split=split)
            if groups.setdefault(group, data) != data or r['timestamp']-r['t']!=r['onset']:
                raise ValueError('Inconsistent archive')
    return sorted(groups.values(), key=lambda r:r['onset'])


def windows(groups):
    days = set()
    for r in groups:
        d = datetime.fromtimestamp(r['onset'], timezone.utc).date()
        if not date(2014, 1, 1) <= d < date(2026, 11, 17):
            raise ValueError('Beyond the recorded archive')
        days.update((d-DAY,d,d+DAY))
    spans = []
    for d in sorted(days):
        if spans and spans[-1][1]==d:
            spans[-1] = (spans[-1][0],d+DAY)
        else:
            spans.append((d,d+DAY))
    return spans


def query(spans):
    times = ' OR '.join("(FireDiscoveryDateTime >= DATE '%s' AND FireDiscoveryDateTime < DATE '%s')"
                        % pair for pair in spans)
    return SERVICE+'?'+urlencode(dict(where="POOState='US-CA' AND IncidentTypeCategory='WF' AND ("+times+')',
                f='json', outFields=FIELDS, returnGeometry='true', outSR='4326', orderByFields='OBJECTID'))


def validate(data, spans):
    if data.get('error') or not isinstance(data.get('features'), list):
        raise ValueError('WFIGS service rejected archive query')
    if data.get('exceededTransferLimit'):
        raise ValueError('Archive query truncated')
    if data.get('features') and data.get('spatialReference',{}).get('wkid') != 4326:
        raise ValueError('Unexpected geographic reference')
    rows = []
    for entry in data['features']:
        r = entry['attributes']
        when = datetime.fromtimestamp(r['FireDiscoveryDateTime']/1000, timezone.utc).date()
        if (set(r)!=set(FIELDS.split(',')) or not any(a<=when<b for a,b in spans)
                or r['POOState']!='US-CA' or r['IncidentTypeCategory']!='WF'):
            raise ValueError('Unexpected record')
        point = entry.get('geometry') or {}
        rows.append(dict(r, mapLatitude=point.get('y'), mapLongitude=point.get('x')))
    return rows


def collect(directory, spans, download):
    url = query(spans)
    key = sha(url.encode())
    cache = directory/(key+'.json')
    if not cache.exists() and not download and len(spans)>1:
        mid = len(spans)//2
        return collect(directory,spans[:mid],False)+collect(directory,spans[mid:],False)
    if not cache.exists():
        if not download:
            raise FileNotFoundError('No pinned offline batch')
        time.sleep(.4)
        result = subprocess.run(['curl','--silent','--show-error','--fail','--retry','2',
            '--max-time','40','--max-filesize','4000000',url], check=True, capture_output=True)
        data = json.loads(result.stdout)
        if data.get('exceededTransferLimit'):
            if len(spans)<2:
                raise ValueError('Split the archive time range')
            mid = len(spans)//2
            return collect(directory,spans[:mid],True)+collect(directory,spans[mid:],True)
        validate(data,spans)
        save(cache, data)
    data = json.loads(cache.read_bytes())
    return validate(data, spans)


def run(root, output, download):
    groups = observations(root)
    spans = windows(groups)
    directory = output/'batches'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    freeze(output/'views.json', groups)
    rows = []
    for n in range(0,len(spans),5):
        rows.extend(collect(directory,spans[n:n+5],download))
        print(min(n+5,len(spans)),len(spans),len(rows),flush=True)
    if len({r['OBJECTID'] for r in rows})!=len(rows):
        raise ValueError('Overlapping records')
    freeze(output/'wfigs.json', rows)
    identity = {k:sha((output/k).read_bytes()) for k in ('views.json','wfigs.json')}
    freeze(output/'identity.json',identity)
    print(len(groups),len(rows),identity['wfigs.json'])


if __name__ == '__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--download',action='store_true')
    run(**vars(p.parse_args()))
