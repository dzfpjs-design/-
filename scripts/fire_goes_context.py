"""Custodian-only GOES-18 CONUS heat context at fixed WFIGS points.

No camera, review, model, field or notification inputs. UTC *scan-start minutes*
are selected before reading the satellite data. The time of product creation
is not a delivery time. Window counts include scans after registration. A
temporally filtered hot pixel is not an independent repeat detection.
Locked source: https://registry.opendata.aws/noaa-goes/
Mask and DQF: https://developers.google.com/earth-engine/datasets/catalog/NOAA_GOES_18_FDCC
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta
from hashlib import md5, sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree

from scripts.fire_blind_infer import digest, encode
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_joint_archive import GOES, UTC, product_times, require
from scripts.fire_joint_overpass import sample

PRODUCT = 'ABI-L2-FDCC'
START = datetime(2023,1,10,tzinfo=UTC)
STEP = timedelta(minutes=5)
LIMIT = 2_000_000
PRIVATE = dict(audience='custodian', blind_review=False, first_smoke_truth=False,
               himawari=False, field_evidence=False, training=False, acceptance=False)


def utc(dt):
    return dt.astimezone(UTC).isoformat().replace('+00:00','Z')


def parse_at(value):
    require(isinstance(value,str) and 'T' in value, 'Require an ISO timestamp with time zone')
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None,'Missing time zone')
    return dt.astimezone(UTC)


def point(lon,lat):
    require(all(type(n) in (int,float) and isfinite(n) for n in (lon,lat))
            and -180<=lon<0 and 0<lat<=90,'Invalid coordinates')
    return [lon,lat]


def events(data):
    """Use explicit coordinates or the published WGS84 point. Never search for a hotter pixel."""
    rows = []
    if isinstance(data,dict):
        require(data.get('spatialReference',{}).get('wkid')==4326
                and not data.get('exceededTransferLimit'),'Require complete WGS84 FeatureSet')
        for feature in data['features']:
            a = feature['attributes']
            require(a['IncidentTypeCategory']=='WF' and type(a['FireDiscoveryDateTime']) is int,
                    'Require WFIGS wildfire and discovery time')
            stamp = datetime.fromtimestamp(a['FireDiscoveryDateTime']/1000,UTC)
            g = feature.get('geometry')
            if g is not None:
                require(g.get('spatialReference',{}).get('wkid',4326)==4326,'Wrong location reference')
                xy,kind = point(g['x'],g['y']),'registry_map'
            else:
                xy,kind = point(a['InitialLongitude'],a['InitialLatitude']),'registry_initial'
            rows.append(dict(id=a['IrwinID'],at=utc(stamp),point=xy,location=kind))
    else:
        require(isinstance(data,list),'Expected an event list')
        for row in data:
            require(set(row)=={'id','at','lon','lat'},'Unexpected input fields')
            rows.append(dict(id=row['id'],at=utc(parse_at(row['at'])),
                             point=point(row['lon'],row['lat']),location='provided'))
    require(rows and all(type(r['id']) is str and re.fullmatch(r'[A-Za-z0-9_.:{}-]{1,100}',r['id'])
                         for r in rows),'Invalid event IDs')
    require(len({r['id'].strip('{}').lower() for r in rows})==len(rows),'Repeated identifier')
    return sorted(rows,key=lambda r:r['id'])


def slots(event,before,after):
    # Nominal CONUS slots start at minutes 01, 06, ... 56. Preserve the exact
    # registration second in all availability checks, even across UTC midnight.
    require(all(type(m) is int and 0<=m<=180 and m%5==0 for m in (before,after))
            and before+after>0,'Use five-minute intervals up to three hours per side')
    anchor = parse_at(event['at']).replace(second=0,microsecond=0)
    begin,end = anchor-timedelta(minutes=before),anchor+timedelta(minutes=after)
    require(START<=begin and end<=datetime.now(UTC)-timedelta(hours=1),'Historical GOES-18 only')
    first = begin+timedelta(minutes=(1-begin.minute)%5)
    return [first+i*STEP for i in range((end-begin)//STEP)]


def prefix(hour):
    return PRODUCT+'/'+hour.strftime('%Y/%j/%H/')


def catalogue(raw,hour):
    expected = prefix(hour)
    require(b'<!' not in raw,'Unexpected XML declarations')
    root = ElementTree.fromstring(raw)
    entries = root.findall('{*}Contents')
    require(root.findtext('{*}Name')=='noaa-goes18' and root.findtext('{*}Prefix')==expected
            and root.findtext('{*}IsTruncated')=='false'
            and root.findtext('{*}KeyCount')==str(len(entries)), 'Incomplete or wrong FDCC listing')
    result = {}
    for entry in entries:
        key = entry.findtext('{*}Key')
        require(key.startswith(expected),'Wrong prefix')
        name = key[len(expected):]
        start,stop,created = product_times(name)
        minute = start.replace(second=0,microsecond=0)
        size,tag = int(entry.findtext('{*}Size')),entry.findtext('{*}ETag')
        require(start.replace(minute=0,second=0,microsecond=0)==hour and start.minute%5==1
                and stop-start<=STEP and minute not in result and 0<size<=LIMIT
                and re.fullmatch(r'"[a-f0-9]{32}"',tag),'Unexpected or ambiguous scan')
        result[minute] = dict(name=name,bytes=size,etag=tag[1:-1])
    return result


def download(url,limit):
    # No redirects, curlrc, arbitrary host, credentials or coordinates in requests.
    require(url.startswith(GOES),'Wrong satellite source')
    return subprocess.check_output(['curl','-q','--proto','=https','-fsS','--connect-timeout','10',
        '--max-time','45','--max-filesize',str(limit),'--retry','2',url])


def private_bytes(path,limit):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink==1
            and path.stat().st_uid==os.getuid() and not path.stat().st_mode&0o077
            and 0<path.stat().st_size<=limit,'Missing or unsafe private file')
    return path.read_bytes()


def locked(path,raw,fetch):
    if fetch and not (path.exists() or path.is_symlink()):
        publish(path,raw)
    require(private_bytes(path,len(raw))==raw,'Frozen results or inputs changed')


def cached(path,url,limit,fetch,validate,reader):
    lock = path.with_name(path.name+'.receipt')
    has_lock = lock.exists() or lock.is_symlink()
    if has_lock or not fetch:
        raw = private_bytes(path,limit)
    else:
        raw = reader(url,limit)
    require(0<len(raw)<=limit,'Invalid response length')
    marker = dict(url=url,bytes=len(raw),sha256=sha256(raw).hexdigest())
    # A lost response or truncated object must never become a frozen gap.
    if has_lock:
        locked(lock,encode(marker),False)
    checked = validate(raw)
    if not has_lock:
        locked(path,raw,fetch)
        locked(lock,encode(marker),fetch)
    return marker,checked


def validate_object(raw,item):
    # These single-part public S3 objects also have a transport checksum.
    # SHA-256 on the received bytes independently binds the persisted replay.
    require(len(raw)==item['bytes'] and raw.startswith(b'\x89HDF\r\n\x1a\n')
            and md5(raw,usedforsecurity=False).hexdigest()==item['etag'],'Incomplete or changed FDCC data')


def classify(cell):
    flag,q = cell['flag'],cell['quality']
    if q==2:
        return 'opaque_cloud'
    if q==0 and flag in (12,32):
        return 'cloud_contaminated'
    return cell['kind']


def observe(path,point_xy):
    from pyproj import Geod
    result = sample(path,tuple(point_xy))
    distance = Geod(ellps='WGS84').inv(*point_xy,*result['center'])[2]
    cells = []
    for i,cell in enumerate(result['cells']):
        cells.append(dict(row=result['row']+i//3-1,col=result['col']+i%3-1,mask=cell['flag'],
                          dqf=cell['quality'],state=classify(cell),filtered=30<=cell['flag']<=35))
    start,end,created = product_times(path.name)
    return dict(start=utc(start),end=utc(end),created=utc(created),
                center=cells[4],center_lonlat=list(result['center']),offset_m=round(distance,2),
                power_mw=result['mw'],neighbors=cells[:4]+cells[5:])

def summarize(event,scans,*,version=2):
    require(version in (1,2),'Unrecognized summary version')
    at = parse_at(event['at'])
    counts = Counter()
    neighbors,consecutive,missing = [],[],[]
    latest = first = previous = first_unfiltered = None
    unfiltered_count = 0
    for scan in scans:
        key = scan['slot']
        center = scan.get('center')
        if not center:
            counts['missing'] += 1
            missing.append(key)
            # A hole found in the final archive must not change which product
            # had been created by registration. Keep v1 only for sealed replays.
            if version==1 and parse_at(key)<=at:
                latest = None
            previous = None
            continue
        kind = center['state']
        counts[kind] += 1
        if kind!='heat' and any(n['state']=='heat' for n in scan['neighbors']):
            neighbors.append(key)
        created = parse_at(scan['created'])
        if created<=at and (latest is None or created>parse_at(latest['created'])):
            latest = scan
        if kind=='heat':
            if first is None or created<parse_at(first['created']):
                first = scan
            if not center['filtered']:
                unfiltered_count += 1
                if first_unfiltered is None or created<parse_at(first_unfiltered['created']):
                    first_unfiltered = scan
            # A filtered flag is correlated with adjacent products, not an
            # independent hot observation from a different sensor.
            if (previous and not previous['center']['filtered'] and not center['filtered']
                    and previous['center_lonlat']==scan['center_lonlat']
                    and parse_at(key)-parse_at(previous['slot'])==STEP):
                consecutive.append([previous['slot'],key])
            previous = scan
        else:
            previous = None
    if latest and ((at-parse_at(latest['created'])).total_seconds()>600
                   or (at-parse_at(latest['start'])).total_seconds()>900):
        latest = None
    def snapshot(row):
        if row is None:
            return None
        summary = dict(slot=row['slot'],state=row['center']['state'],created=row['created'],
                       creation_minus_registration_s=(parse_at(row['created'])-at).total_seconds())
        if version==2:
            summary['filtered'] = row['center']['filtered']
        return summary
    result = dict(**event,counts=dict(counts),last_created_by_registration=snapshot(latest),
                  first_center_heat_product=snapshot(first),neighbor_heat_only=neighbors,
                  consecutive_unfiltered_center_heat=consecutive,scans=scans)
    if version==2:
        result.update(unfiltered_center_heat_count=unfiltered_count,
                      first_unfiltered_center_heat_product=snapshot(first_unfiltered),
                      missing_slots=missing)
    return result


def legacy_reader(root):
    """Reuse only the two public 2025 sequences, never read camera or review files."""
    from scripts.fire_joint_archive import HOURS, GOES_PIN, fingerprints, satellite_index
    known = {}
    names = []
    for hour in HOURS:
        part = PRODUCT+'/2025/'+hour+'/'
        known[GOES+'?list-type=2&prefix='+part] = root/'list'/(hour.replace('/','-')+'.xml')
        for name in satellite_index(root,hour):
            names.append(name)
            known[GOES+part+name] = root/'goes'/name
    fingerprints(root/'goes',names,GOES_PIN)
    def get(url,limit):
        require(url in known,'Hour outside the public 2025 archive')
        return private_bytes(known[url],limit)
    return get


def run(folder,data,before,after,*,fetch=False,verify=None,archive=None):
    require(sum((bool(fetch),verify is not None,archive is not None))==1,'Specify one source')
    queries = events(data)
    timelines = {q['id']:slots(q,before,after) for q in queries}
    needed = sorted({slot for timeline in timelines.values() for slot in timeline})
    plan = dict(events=queries,input_sha256=digest(data),before=before,after=after,
                satellite='GOES-18',product=PRODUCT,source=GOES,version=2,
                window='UTC registration minute, nominal slots, exclusive upper bound',**PRIVATE)
    require(folder.resolve()==folder.absolute(),'Linked destination')
    for parent in (folder,*folder.parents):
        require(not any((parent/key).exists() for key in ('review.sqlite','mapping','public.key',
            'private.key','inventory.json')), 'Separate custodian and review directories')
    write = verify is None
    if write:
        folder.mkdir(mode=0o700,exist_ok=True)
    private_folder(folder)
    report = folder/'context.json'
    if verify is not None:
        require(isinstance(verify,str) and re.fullmatch('[a-f0-9]{64}',verify)
                and sha256(private_bytes(report,128*1024*1024)).hexdigest()==verify,
                'Unrecognized source receipt')
    request = folder/'request.json'
    if not request.exists():
        require(not any(folder.iterdir()),'Choose a fresh private directory')
    elif private_bytes(request,len(encode(plan)))==encode(dict(plan,version=1)):
        # Old requests bind exact v1 output bytes. Never rewrite or migrate
        # them in place, even when resuming an interrupted download.
        plan['version'] = 1
    write = write and not report.exists()
    locked(request,encode(plan),write)
    reader = legacy_reader(archive) if archive is not None and write else download
    indexes,objects,sources = {},{},{}
    for slot in needed:
        hour = slot.replace(minute=0)
        path = prefix(hour)
        if hour not in indexes:
            link = GOES+'?list-type=2&prefix='+path
            key = hour.strftime('%Y-%j-%H.xml')
            record,rows = cached(folder/key,link,65536,write,lambda raw:catalogue(raw,hour),reader)
            indexes[hour] = rows
            sources[key] = record
        item = indexes[hour].get(slot)
        if item:
            name = item['name']
            record,_ = cached(folder/name,GOES+path+name,item['bytes'],write,
                              lambda raw:validate_object(raw,item),reader)
            sources[name] = record
            objects[slot] = name
    results = []
    for q in queries:
        scans = []
        for minute in timelines[q['id']]:
            name = objects.get(minute)
            if name:
                scans.append(dict(slot=utc(minute),object=name,**observe(folder/name,q['point'])))
            else:
                scans.append(dict(slot=utc(minute),gap='not_in_complete_listing'))
        results.append(summarize(q,scans,version=plan['version']))
    body = encode(dict(request=digest(plan),sources=sources,events=results,**PRIVATE))
    locked(report,body,write)
    return sha256(body).hexdigest()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out',type=Path)
    parser.add_argument('--events',type=Path)
    parser.add_argument('--at')
    for key in ('lon','lat'):
        parser.add_argument('--'+key,type=float)
    for key in ('before','after'):
        parser.add_argument('--'+key,type=int,default=30)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--fetch',action='store_true')
    mode.add_argument('--from-archive',type=Path)
    mode.add_argument('--verify',metavar='RECEIPT')
    args = parser.parse_args()
    try:
        if args.events is not None:
            require(args.lon is args.lat is args.at is None,'Ambiguous input')
            require(args.events.is_file() and not args.events.is_symlink()
                    and args.events.stat().st_size<=8_000_000,'Invalid metadata file')
            data = json.loads(args.events.read_bytes())
        else:
            data = [dict(id='point',lon=args.lon,lat=args.lat,at=args.at)]
        receipt = run(args.out,data,args.before,args.after,fetch=args.fetch,
                      archive=args.from_archive,verify=args.verify)
        print('SHA256',receipt)
    except (ValueError,TypeError,KeyError,OverflowError,OSError,ElementTree.ParseError,
            subprocess.CalledProcessError,RuntimeError) as exc:
        print('卫星资料未核验完成。请核对输入、资料来源和私有目录后重试。',type(exc).__name__,
              file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
