"""Read public California wildfire registry snapshots. No access to predictions or camera pixels."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode

from scripts.fire_archive_clips import read, ZONE
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_boundary_archive import STEM, locate
from scripts.fire_cohort_land import FIELDS
from scripts.fire_incident_source import SERVICE
from scripts.fire_incident_units import canonical

# Buffered before each selection to include still-open incidents in the same view.
PERIODS = {'summer': ('2026-06-21','2026-09-24'), 'winter': ('2026-11-20','2026-12-24')}
SIZE = 500
REGISTRY = '4e383e339f61ed3fc31bb409de8bfe8e25a7e386671ea2a9ccc6a1980e2a46d2'


def eligible(local):
    day = local.strftime('%Y%m%d')
    return ('20260722'<=day<='20260922' or '20261221'<=day<='20261222') and 6<=local.hour<19


def parts(station, reported):
    local = datetime.fromtimestamp(reported,ZONE)
    check(eligible(local))
    start = local.hour*60+local.minute-30
    rows = []
    for q in range(start//180,(start+59)//180+1):
        stem = f"{local:%Y%m%d}_{station}_Q{q+1}"
        check(re.fullmatch(STEM,stem))
        rows.append(dict(stem=stem,start=max(0,start-180*q),stop=min(180,start+60-180*q)))
    return rows


def select(row, clips):
    chosen, epochs = [], []
    view = row['view']
    check(view['parts']==parts(view['camera'],row['reported']))
    for part in view['parts']:
        clip = clips.get(part['stem'])
        span = locate(part,clip.epochs) if clip else None
        if span is None:
            return None
        a,b = span
        chosen.append(dict(stem=part['stem'],start=a,stop=b,sha256=clip.digest))
        epochs.extend(clip.epochs[a:b])
    check([t//60-row['reported']//60 for t in epochs]==list(range(-30,30)))
    return dict(parts=chosen,epochs=epochs,source=digest([chosen,epochs]))


def query(period, offset=None):
    begin,end = PERIODS[period]
    args = dict(f='json',where="POOState='US-CA' AND IncidentTypeCategory='WF' AND "
                f"FireDiscoveryDateTime >= DATE '{begin}' AND FireDiscoveryDateTime < DATE '{end}'")
    if offset is None:
        args.update(returnIdsOnly='true')
    else:
        args.update(outFields=FIELDS+',IncidentName', resultOffset=offset, resultRecordCount=SIZE,
                    orderByFields='OBJECTID', returnGeometry='true', outSR=4326)
    return SERVICE+'?'+urlencode(args)


def request(url):
    raw = subprocess.check_output(['curl','-q','--proto','=https','-fsS','--max-time','40',
                                   '--max-filesize','4000000','--retry','2',url])
    check('error' not in json.loads(raw),'Registry unavailable')
    return raw


def validate(page, expected):
    check(page['spatialReference']['wkid']==4326 and
          [f['attributes']['OBJECTID'] for f in page['features']]==expected,
          'Registry changed during collection')
    for feature in page['features']:
        a = feature['attributes']
        check(a['POOState']=='US-CA' and a['IncidentTypeCategory']=='WF' and
              isinstance(a['FireDiscoveryDateTime'],int) and set(FIELDS.split(','))<=a.keys())


def collect(folder):
    private_folder(folder)
    manifest = {}
    for period in PERIODS:
        ids = sorted(json.loads(request(query(period)))['objectIds'])
        check(ids and len(ids)==len(set(ids)))
        pages = []
        for offset in range(0,len(ids),SIZE):
            url = query(period,offset)
            path = folder/(sha256(url.encode()).hexdigest()+'.json')
            check(not path.is_symlink())
            if not path.exists():
                raw = request(url)
                validate(json.loads(raw),ids[offset:offset+SIZE])
                publish(path,raw)
            raw = path.read_bytes()
            validate(json.loads(raw),ids[offset:offset+SIZE])
            pages.append(sha256(raw).hexdigest())
        check(sorted(json.loads(request(query(period)))['objectIds'])==ids,'Changed incident set')
        manifest[period] = dict(ids=ids,pages=pages)
        print(period,len(ids),len(pages),flush=True)
    print(freeze(folder/'registry.json',manifest))


def records(folder, pin):
    manifest = json.loads(read(folder/'registry.json',pin))
    check(manifest.keys()==PERIODS.keys())
    result = {}
    for period,snapshot in manifest.items():
        ids = snapshot['ids']
        check(ids and ids==sorted(set(ids)) and len(snapshot['pages'])==(len(ids)+SIZE-1)//SIZE)
        for index,digest in enumerate(snapshot['pages']):
            offset = index*SIZE
            name = sha256(query(period,offset).encode()).hexdigest()+'.json'
            page = json.loads(read(folder/name,digest))
            validate(page,ids[offset:offset+SIZE])
            for feature in page['features']:
                a = feature['attributes']
                uid = canonical(a['IrwinID'])
                check(uid not in result)
                result[uid] = feature
    return result


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    collect(args.folder)
