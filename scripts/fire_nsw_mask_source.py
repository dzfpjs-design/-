"""NOAA AHI cloud product, current native NSW cells only. No interpolation or future scan."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
import sys
import time
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_nsw_review import HANDOVER, RECIPE, RESULTS


def cases(root):
    part = root/'later'
    original = verified_json(part/'comparison.json', RESULTS['later'])
    data = verified_json(part/'predictions.json', original['prediction'])
    extra = verified_json(root/'handover'/'results.json',HANDOVER)
    require(data['recipe']==extra['recipe']==RECIPE and extra['comparison']==RESULTS['later']
            and not any(t[k] for t in [extra,original] for k in ('acceptance','field_evidence')),
            'Mismatched development archive')
    rows={r['key']:r for r in original['outcomes']}
    require(rows.keys()==data['records'].keys() and len(rows)==len(original['outcomes'])==387,
            'Missing or duplicate original cells')
    full={}
    for key,row in rows.items():
        full[key]=row | dict(satellite=9,current=data['records'][key]['current'])
    replaced=set()
    for r in extra['outcomes']:
        prior=rows[r['key']]
        require(prior['quality']=='missing' and prior['season']==202526 and not prior['eligible']
                and all(prior[k]==r[k] for k in ('event','tag','slot','polar'))
                and r['satellite']=='Himawari-8' and r['key'] not in replaced, 'Invalid satellite substitution')
        replaced.add(r['key'])
        del full[r['key']]
        full['H08-'+r['key']]=r | dict(satellite=8)
    require(len(full)==387 and len(replaced)==39 and sum(v['eligible'] is True for v in full.values())==319,
            'Wrong observation count')
    return full


def selection(root):
    slots=defaultdict(dict)
    for k,row in cases(root).items():
        if not row['eligible']:
            continue
        report=row['current']
        stamp=datetime.fromisoformat(row['slot'])
        sat=row['satellite']
        x,y=report['pixel']
        require(stamp.utcoffset()==timedelta(0) and stamp.minute%10==stamp.second==stamp.microsecond==0
                and 1<=x<=5500 and 1<=y<=5500 and row['observed_at']==report['observed_at'], 'Bad native pixel')
        slots[str(sat)+stamp.strftime('%Y%m%d%H%M')][k]=dict(
            slot=row['slot'],satellite=sat,x=x,y=y,observed_at=row['observed_at'],
            b13_at=report['observed13_at'],latitude=report['latitude'],longitude=report['longitude'])
    require(len(slots)==129 and sum(map(len,slots.values()))==319,'New slot plan')
    return dict(slots)


def target(key):
    require(re.fullmatch('[89][0-9]{12}',key) is not None,'Invalid satellite and slot')
    stamp=datetime.strptime(key[1:],'%Y%m%d%H%M').replace(tzinfo=timezone.utc)
    base=f'https://noaa-himawari{key[0]}.s3.amazonaws.com/'
    return base,stamp.strftime('AHI-L2-FLDK-Clouds/%Y/%m/%d/%H%M/'),stamp


def read_bytes(url,limit,headers=None,size=None):
    for attempt in range(4):
        try:
            with urlopen(Request(url,headers=headers or {}),timeout=22) as res:
                require(res.url==url and res.status==(206 if headers else 200),'Unexpected response')
                if headers:
                    match=headers['Range'][6:]
                    require(res.headers.get('ETag')==headers['If-Match'] and
                            res.headers.get('Content-Range')=='bytes '+match+'/'+str(size),
                            'Object version or selected range changed')
                raw=res.read(limit+1)
                require(0<len(raw)<=limit and (not headers or len(raw)==limit),'Incomplete object')
                return raw
        except (OSError,TimeoutError):
            if attempt==3:
                raise
            time.sleep(1+attempt)


def parse(key,raw):
    base,prefix,stamp=target(key)
    require(len(raw)<=65536 and b'<!' not in raw, 'Invalid object index')
    doc=ET.fromstring(raw)
    require(doc.findtext('{*}IsTruncated')=='false' and doc.findtext('{*}Prefix')==prefix
            and doc.findtext('{*}Name')==f'noaa-himawari{key[0]}', 'Incorrect object list')
    options=[]
    for t in doc.findall('{*}Contents'):
        name=t.findtext('{*}Key')
        if not name.startswith(prefix+'AHI-CMSK_'):
            continue
        pattern=r'AHI-CMSK_v1r1_h0'+key[0]+'_s'+key[1:]+r'[0-9]{3}_e([0-9]{15})_c([0-9]{15})\.nc'
        m=re.fullmatch(pattern,name[len(prefix):])
        require(m is not None,'Unexpected CMSK revision or timestamp')
        end,created=[datetime.strptime(i,'%Y%m%d%H%M%S%f').replace(tzinfo=timezone.utc) for i in m.groups()]
        require(stamp<end<=stamp+timedelta(minutes=10) and end<=created,'Invalid time order')
        etag=t.findtext('{*}ETag')
        size=int(t.findtext('{*}Size'))
        require(re.fullmatch('"[0-9a-f]{32}(-[1-9][0-9]{0,3})?"',etag) and 0<size<600_000_000,
                'Invalid object size or tag')
        options.append(dict(url=base+name,etag=etag,size=size,created=created.isoformat(),end=end.isoformat()))
    require(len(options)<=1,'Multiple versions of the cloud product')
    return options[0] if options else None


def inventory(root,folder,download=False):
    requested=selection(root)
    folder=directory(folder)
    out=directory(folder/'catalog')
    publish(folder/'selection.json',dict(acceptance=False,field_evidence=False,slots=requested,
                                        comparison=RESULTS['later'],handover=HANDOVER))
    def one(key):
        path=out/(key+'.xml')
        require(not path.is_symlink(),'Invalid cache link')
        if not path.exists() and download:
            base,prefix,_=target(key)
            raw=read_bytes(base+'?list-type=2&prefix='+prefix,65536)
            parse(key,raw)
            temp=path.with_suffix(f'.{os.getpid()}.part')
            with temp.open('xb') as f:
                f.write(raw)
            temp.replace(path)
        raw=path.read_bytes()
        return key,dict(index=sha256(raw).hexdigest(),product=parse(key,raw))
    with ThreadPoolExecutor(6) as pool:
        entries=dict(pool.map(one,sorted(requested)))
    publish(folder/'inventory.json',dict(plan=digest((folder/'selection.json').read_bytes()),entries=entries))
    print(len(entries),sum(bool(item['product']) for item in entries.values()),
          digest((folder/'inventory.json').read_bytes()),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    inventory(Path(sys.argv[1]),Path(sys.argv[2]),'--download' in sys.argv)
