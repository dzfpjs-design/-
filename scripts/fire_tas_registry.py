"""Tasmanian fire perimeters for offline satellite matching. Never label a pixel as burning."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

LAYER = 'https://services.thelist.tas.gov.au/arcgis/rest/services/Public/EmergencyManagementPublic/MapServer/1'
CATALOG = 'https://data.thelist.tas.gov.au/datagn/srv/eng/metadata.show?currTab=simple&id=963'
WHERE = "IGN_SEASON>=20232024 AND FIRE_TYPE='Bushfire'"
COLUMNS = ('OBJECTID,FIRE_ID,INCD_NO,FIRE_NAME,INCD_START,IGN_DATE,INCD_END,FIRE_AR_HA,'
           'STATE,IGN_SEASON,FIRE_TYPE,IGN_CAUSE1,IGN_CAUSE2,B_CAP_DATE,B_CAP_TYPE,REVISION')
IDENTITY = 'OBJECTID,FIRE_ID,INCD_NO,FIRE_NAME,FIRE_TYPE,IGN_SEASON,FIRE_AR_HA,REVISION'
BATCH = 25
PLAN = dict(layer=LAYER+'?f=json',
            count=LAYER+'/query?'+urlencode(dict(where=WHERE,returnCountOnly='true',f='json')),
            registry=LAYER+'/query?'+urlencode(dict(where=WHERE,outFields=COLUMNS,orderByFields='FIRE_ID',
                                                    returnGeometry='false',f='json')))
PIN = '72d5d3a992ffa3c282b36b2000c9a3d819d88922f5a4cb96e9b4c30945e418e0'


def check(ok,reason):
    if not ok:
        raise ValueError(reason)


def encode(value):
    return (json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))+'\n').encode()


def digest(data):
    return sha256(data).hexdigest()


def save(path,data):
    if path.exists():
        check(not path.is_symlink() and path.read_bytes()==data,'Frozen record changed: '+path.name)
        return
    with NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name,path)


def fetch(url):
    raw = subprocess.run(['curl','-q','-fsS','--retry','2','--retry-delay','2','--max-time','75',
                          '--max-filesize','72000000','--proto','=https',url],
                         check=True,stdout=subprocess.PIPE).stdout
    result = json.loads(raw)
    check(isinstance(result,dict) and not result.get('error') and not result.get('exceededTransferLimit'),
          'Incomplete ArcGIS response')
    return raw


def request(folder,name,url,remote):
    path = folder/(name+'.json')
    check(not path.is_symlink(),'Unsafe record')
    if remote and not path.exists():
        raw = fetch(url)
        save(path,encode(dict(url=url,retrieved=datetime.now(timezone.utc).isoformat(),
                              response_sha256=digest(raw),payload=raw.decode())))
    receipt = json.loads(path.read_bytes())
    check(receipt['url']==url and receipt['response_sha256']==digest(receipt['payload'].encode()),
          'Changed source response')
    check(datetime.fromisoformat(receipt['retrieved']).tzinfo is not None,'Missing clock')
    return dict(url=url,retrieved=receipt['retrieved'],response_sha256=receipt['response_sha256'],
                file=name+'.json',sha256=digest(path.read_bytes())),json.loads(receipt['payload'])


def catalog(folder,remote):
    files = {}
    data = {}
    for k,url in PLAN.items():
        files[k],data[k] = request(folder,k,url,remote)
    check(data['layer']['name']=='Fire History All' and data['layer']['geometryType']=='esriGeometryPolygon',
          'Unexpected service')
    rows = [r['attributes'] for r in data['registry']['features']]
    ids = [r['FIRE_ID'] for r in rows]
    check(len(ids)==data['count']['count']==460 and ids==sorted(set(ids)) and
          all(type(i) is int and i>0 for i in ids) and len({r['OBJECTID'] for r in rows})==len(ids),
          'Incomplete campaign or duplicate object')
    return files,rows


def geometry_job(folder,chunk,remote):
    ids = ','.join(str(r['FIRE_ID']) for r in chunk)
    name = 'map-%s-%s'%(chunk[0]['FIRE_ID'],chunk[-1]['FIRE_ID'])
    url = LAYER+'/query?'+urlencode(dict(where=WHERE+' AND FIRE_ID IN ('+ids+')',
                                        outFields=IDENTITY,orderByFields='FIRE_ID',returnGeometry='true',
                                        outSR='4326',f='geojson'))
    receipt,data = request(folder,name,url,remote)
    return name,receipt,data


def download(folder):
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    check(folder.resolve()==folder.absolute() and not folder.stat().st_mode&0o077,'Use a private local directory')
    _,rows = catalog(folder,True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(geometry_job,folder,rows[i:i+BATCH],True) for i in range(0,len(rows),BATCH)]
        for job in jobs:
            name,_,data = job.result()
            print(name,len(data['features']),flush=True)

def envelope(shape):
    check(shape['type'] in ('Polygon','MultiPolygon'),'Not a perimeter')
    pieces = [shape['coordinates']] if shape['type']=='Polygon' else shape['coordinates']
    check(bool(pieces),'No parts')
    w,s,e,n = 180,90,-180,-90
    points = holes = 0
    for polygon in pieces:
        check(bool(polygon),'Missing exterior')
        holes += len(polygon)-1
        for ring in polygon:
            check(len(ring)>=4 and ring[0]==ring[-1] and len({tuple(x) for x in ring})>=3,'Invalid ring')
            for x,y in ring:
                check(143<x<149 and -44<y<-39,'Out of Tasmania')
                w,e,s,n = min(w,x),max(e,x),min(s,y),max(n,y)
                points += 1
    check(w<e and s<n,'Empty boundary')
    return dict(bbox=[w,s,e,n],parts=len(pieces),holes=holes,vertices=points)


def pair(row,feature,filename):
    check(feature['type']=='Feature' and row['FIRE_TYPE']=='Bushfire'
          and row['STATE']=='TAS (Tasmania)' and row['IGN_SEASON'] in (20232024,20242025,20252026)
          and 0<row['FIRE_AR_HA']<1e7,'Wrong record scope')
    prop = feature['properties']
    for k in IDENTITY.split(','):
        if k=='FIRE_AR_HA':
            check(math.isclose(prop[k],row[k],rel_tol=1e-12),'Area changed between requests')
        else:
            check(prop[k]==row[k],'Changed boundary identity')
    return dict(**row,source=filename,**envelope(feature['geometry']))


def clean(text):
    return ' '.join((text or '').casefold().split())


def flags(row):
    number = row['INCD_NO']
    out = []
    if not number:
        out.append('no_incident')
    elif not re.fullmatch('[0-9]{8}',number):
        # Preserve values as provided. Never repair or remove zeros on the government's behalf.
        out.append('atypical_number')
    if clean(row['FIRE_NAME']) in ('','unknown','unnamed','nil','n/a'):
        out.append('missing_name')
    dates = [row[k] for k in ('IGN_DATE','INCD_START','INCD_END')]
    if any(t is None for t in dates):
        out.append('missing_date')
    elif any(type(t) is not int or t%86400000 for t in dates):
        out.append('date_precision')
    else:
        year = row['IGN_SEASON']//10000
        start = datetime(int(year),7,1,tzinfo=timezone.utc).timestamp()*1000
        stop = datetime(int(year)+1,7,1,tzinfo=timezone.utc).timestamp()*1000
        if not start<=dates[0]<stop:
            out.append('season_mismatch')
        if dates[0]!=dates[1]:
            out.append('different_dates')
        if max(dates[:2])>dates[-1]:
            out.append('reversed_dates')
    return out


def nearby(a,b):
    """Conservative rectangular screen for overlapping days, not pixel matching or a merge."""
    left = [t for row in (a,b) for t in (row['INCD_START'],row['IGN_DATE'],row['INCD_END'])]
    if all(type(t) is int for t in left) and max(min(left[:2]),min(left[3:5]))>min(left[2],left[5]):
        return False
    w,s,e,n = a['bbox']
    left,y,r,t = b['bbox']
    # Lower bounds in metres per degree in 39-44 S. Diagonal neighbours stay in review.
    return max(w-r,left-e,0)*80000<=375 and max(y-n,s-t,0)*110000<=375


def annotate(items):
    numbers = Counter(clean(x['INCD_NO']) for x in items if x['INCD_NO'])
    names = Counter((clean(x['FIRE_NAME']),x['IGN_DATE']) for x in items)
    for row in items:
        issues = flags(row)
        if numbers[clean(row['INCD_NO'])]>1:
            issues.append('repeated_number')
        if names[clean(row['FIRE_NAME']),row['IGN_DATE']]>1:
            issues.append('same_name_day')
        near = [x['FIRE_ID'] for x in items if x['FIRE_ID']!=row['FIRE_ID'] and nearby(x,row)]
        row.update(flags=issues,candidate=not issues,near=near,isolated=not issues and not near,
                   status='awaiting_confirmation')
    return dict(total=len(items),distinct_nonempty_numbers=len(numbers),
                flags=dict(Counter(f for r in items for f in r['flags'])),
                candidate=sum(r['candidate'] for r in items),isolated=sum(r['isolated'] for r in items),
                near=sum(bool(r['near']) for r in items),large=sum(r['FIRE_AR_HA']>=100 for r in items),
                large_candidates=sum(r['FIRE_AR_HA']>=100 and r['candidate'] for r in items),
                large_isolated=sum(r['FIRE_AR_HA']>=100 and r['isolated'] for r in items),
                **{key:sum(r[key] for r in items) for key in ('vertices','holes','parts')})


def compile_index(folder):
    files,rows = catalog(folder,False)
    records = []
    for start in range(0,len(rows),BATCH):
        batch = rows[start:start+BATCH]
        name,source,data = geometry_job(folder,batch,False)
        files[name] = source
        check(data['type']=='FeatureCollection' and len(data['features'])==len(batch)
              and not data.get('exceededTransferLimit'),'Partial geometry batch')
        records.extend(pair(row,feature,source['file']) for row,feature in zip(batch,data['features']))
    return dict(summary=annotate(records),records=records,sources=files,catalog=CATALOG,
                attribution='Department of Natural Resources and Environment Tasmania, Fire History, CC BY 3.0 AU',
                date_resolution='calendar_day_only',crs='WGS84 longitude,latitude',bbox_buffer_m=375,
                limitations=['Satellite-assisted boundaries may combine multiple mapping methods.',
                             'An incident number or a separated rectangle does not prove fire independence.',
                             'No perimeter or date proves simultaneous burning, smoke or clear-sky visibility.'],
                observations=0,acceptance=False,training=False,field_evidence=False)

def verify(folder):
    data = compile_index(folder)
    raw = encode(data)
    path = folder/'registry-index.json'
    check(digest(raw)==PIN and not path.is_symlink() and path.read_bytes()==raw,'Unpinned inventory')
    return data


if __name__=='__main__':
    os.umask(0o077)
    _,action,directory = sys.argv
    folder = Path(directory)
    if action=='collect':
        download(folder)
        result = compile_index(folder)
        save(folder/'registry-index.json',encode(result))
        print('Local candidate snapshot only',digest(encode(result)))
    else:
        check(action=='verify','Use collect or verify')
        result = verify(folder)
    print(result['summary'])
