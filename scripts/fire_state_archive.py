"""Read the pinned California fire perimeter release for the original camera archive."""
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

from scripts.fire_incident_links import canonical

SERVICE = ('https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/'
           'California_Historic_Fire_Perimeters/FeatureServer/0')
FIELDS = ('OBJECTID,YEAR_,STATE,AGENCY,UNIT_ID,FIRE_NAME,INC_NUM,IRWINID,ALARM_DATE,'
          'CONT_DATE,OBJECTIVE,GIS_ACRES,COMPLEX_NAME,COMPLEX_ID,GlobalID')
WFIGS='cd6bb481f26b552fc45f42d4ab0e2531f538f2f7767dea1466ea041e4dd5b4e3'
LINKS='2abb8ed2da163b51c2aab9906911f129fcc0415f13265cdd40d48134db30d296'
CAMERAS='64ebb29bddf3f96239c5c2fe14a5689378e008ed99376b3ccd2e42b64b6a0563'
# Raw responses, including empty years. A revision requires an explicit new snapshot.
HASHES = {
    'rings0':'59248a198d250421c2163cf951065e562543c6b20d5d854bb9291df082fae89e',
    'rings1':'79e3e934c858740fa8f576fc654b288b983bede4401cb1506718f4bf8d1f1859',
    'rings2':'8ea6c38e6137237220d0819b75f0a98c21857ad85448050f7d837097a447bcd2',
    'rings3':'61095062a9eac8a3f230342cc5712308b072f7fc90847eba22e1a55f0263ea7a',
    'rings4':'a3d83003a3c7f2bfd12337053acb4623ae81a01af7ab2a6b21e10a0ba1f26e80',
    'rings5':'6c31cf5703d0d093cbe9c7cd2b0cbe93e2728d5778c2f5d3613af90ca3565e4f',
    'rings6':'74f8dae8c70fae293483c82fadabc1a4e8562adc7e8bf9151da83df1abadb7d7',
    'meta':'78eb5353812f8c9fdc72a43db2b728fbc6f2a66611307021f35c626bb24fdf47',
    'table2016':'77836c8507377f308f423dcb661dba09f31c450dfd15dc93e08e34727979a05a',
    'table2017':'59063cca64adc9ce94a52445b87282bbea19c1c7c4cc608f2d0d4b36a07667a5',
    'table2018':'06c25b8751c616d534c40af053f12791ce51eb81a33a920fa187b1972f7df2f4',
    'table2019':'7d3667f58d2d0407969443d9078f96ca9ce29209a400c880424a62fe5510efb5',
    'table2020':'bbcbd834d15b9a606e995f5a1b4e3eb324637abcf116ad33fbaac5bbd21b1a4e',
    'table2021':'b4c330bf3f23bbc1766edf40ac8f335ed3e8c621d00661b1a250d38147483809',
    'table2022':'4e0896dc004a410a588ca4bcb3511ec7ef41d064ed24257deb732ed3fde6390b',
    'table2023':'c00bf016d8964cc58e7055c04db49ef2b0e3f72a59013e33b8ea4e5269d83df5',
    'table2024':'cd422a9f875d33a0acb38ddfdc621efd63a7d716555a5d4209e3866e6951d5d3',
    'table2025':'f33a254453024c7bd67533432ce2a42bf6eff7b9d3894744ac4cee45cc85f1c0',
    'table2026':'7df82b9c31dac75b1b5e6bcb801e33cfe9dc448a9878c393781480c6d9052fa3',
}


def verify(raw, expected):
    if sha256(raw).hexdigest()!=expected:
        raise ValueError('Snapshot mismatch. Do not mix perimeter releases.')
    return json.loads(raw)


def incident_id(value):
    try:
        key=UUID(str(value).strip())
    except ValueError:
        return None
    return str(key) if key.int else None


def date_key(stamp):
    # FRAP date-only fields encoded at UTC midnight are civil dates, not UTC ignition times.
    return datetime.fromtimestamp(stamp/1000,timezone.utc).strftime('%Y%m%d')


def source(root, name, params, download):
    key=HASHES[name]
    target=root/(name+'.json')
    if not target.exists() and download:
        from urllib.request import urlopen
        url=SERVICE+('?' if name=='meta' else '/query?')+urlencode(params)
        with urlopen(url,timeout=40) as response:
            if response.status!=200 or not response.geturl().startswith(SERVICE):
                raise ValueError('Unexpected archive response')
            raw=response.read(16*1024*1024)
        verify(raw,key)
        store(target,raw)
    return verify(target.read_bytes(),key)


def store(path,raw):
    if path.exists():
        if path.read_bytes()!=raw:
            raise ValueError('A different output is already present')
        return
    path.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    with tmp.open('wb') as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    tmp.replace(path)


def save(path,data):
    raw=json.dumps(data,separators=(',',':'),sort_keys=True,allow_nan=False,ensure_ascii=False).encode()
    store(path,raw)
    return sha256(raw).hexdigest()


def requested(views, records):
    ids=set()
    by_id=defaultdict(list)
    by_day=defaultdict(list)
    for row in records:
        if (key:=incident_id(row.get('IRWINID'))):
            by_id[key].append(row['OBJECTID'])
        if (name:=canonical(row['FIRE_NAME'])):
            by_day[name,date_key(row['ALARM_DATE'])].append(row['OBJECTID'])
    for v in views:
        for item in v['potential']:
            ids.update(by_id.get(incident_id(item['irwin']),()))
        if (name:=canonical(v['fire'][9:])):
            ids.update(by_day.get((name,v['fire'][:8]),()))
    return sorted(ids)


def shapes(packet, wanted, index):
    if (packet.get('geometryType')!='esriGeometryPolygon' or packet.get('exceededTransferLimit')
            or packet['spatialReference']['wkid']!=4326):
        raise ValueError('Incomplete or unprojected geometry response')
    result={}
    for row in packet['features']:
        p=row['attributes']
        oid=p['OBJECTID']
        rings=row['geometry']['rings']
        if (oid not in wanted or oid in result or index[oid]!=p or not rings
                or any(len(ring)<4 or ring[0]!=ring[-1] for ring in rings)
                or not all(-126<lon<-112 and 30<lat<44 for ring in rings for lon,lat in ring)):
            raise ValueError('Perimeter changed or repeated')
        result[oid]=rings
    if set(result)!=set(wanted):
        raise ValueError('Missing perimeter')
    return result


def fetch(base, *, download=False):
    raw=base/'州记录'/'原始记录'
    views=verify((base/'WFIGS-geo/crosscheck.json').read_bytes(),LINKS)['views']
    officials=verify((base/'WFIGS-geo/wfigs.json').read_bytes(),WFIGS)
    cameras=verify((base/'exact-views.json').read_bytes(),CAMERAS)['by_view']
    meta=source(raw,'meta',dict(f='json'),download)
    if meta['serviceItemId']!='c3c10388e3b24cec8a954ba10458039d':
        raise ValueError('Unexpected state publisher')
    mapping={}
    years={}
    for year in range(2016,2027):
        query=dict(where='YEAR_='+str(year),outFields=FIELDS,orderByFields='OBJECTID',
                   returnGeometry='false',f='json')
        table=source(raw,'table'+str(year),query,download)
        if table.get('exceededTransferLimit') or 'error' in table:
            raise ValueError('Incomplete inventory')
        years[str(year)]=len(table['features'])
        for item in table['features']:
            p=item['attributes']
            if p['YEAR_']!=year or p['OBJECTID'] in mapping or set(p)!=set(FIELDS.split(',')):
                raise ValueError('Cross-year or repeated state record')
            mapping[p['OBJECTID']]=p
    ids=requested(views,mapping.values())
    polygons={}
    for start in range(0,len(ids),7):
        batch=ids[start:start+7]
        query=dict(objectIds=','.join(map(str,batch)),outFields=FIELDS,outSR=4326,
                   returnGeometry='true',f='json')
        packet=source(raw,'rings'+str(start//7),query,download)
        polygons.update(shapes(packet,batch,mapping))
    return views,officials,cameras,mapping,polygons,years
