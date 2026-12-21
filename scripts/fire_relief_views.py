"""Find additional historical views on geometry alone, before any media requests."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

from scripts.fire_camera_relief import (ARCHIVE, TILES, OFFLINE, RADIUS, Surface, geometry,
                                        minimum, profile, read, require, variants)

SITES = '69bf5c2798947575c65a1011790a7a471dfde1da657a0263be296ae7bdcb0e37'
RELIEF = '27a6293c6e4933d3ce4a3ae023d8b1b326e6e22c39fb887a3bd22d2e8299acd9'
CAMERA = r'[A-Za-z0-9]+-[nesw]-mobo-c'


def options(earth,sites,p,q):
    for name,station in sites.items():
        a = station['long'], station['lat']
        az,_,length = earth.inv(*a,*q)
        if not 1000<=length<=55000 or earth.inv(*a,*p)[2]<500:
            continue
        for key,camera in station.get('cams',{}).items():
            if (not re.fullmatch(CAMERA,key) or camera.get('active')!='y'
                    or camera.get('owner')!='hpwren'):
                continue
            margin = camera['horizontalView']/2 - abs((az-camera['azimuth']+180)%360-180)
            if margin>=6:
                yield dict(site=name,instrument=key,point=a,margin=margin,meters=length)


def heights(earth,surface,p,q):
    # Sweep a wider height range here. Catalog AGL may be zero or lack units.
    result = []
    for a in variants(earth,p,30):
        for b in variants(earth,q,150):
            length,z = profile(earth,surface,a,b)
            result += [minimum(z,length,1,RADIUS)[0],minimum(z,length,60,RADIUS*4/3)[0]]
    return min(result),max(result)


def plan(archive,tiles,profiles,sites,out):
    from pyproj import Geod
    earth = Geod(ellps='WGS84')
    sites = json.loads(read(sites,SITES).decode().split('=',1)[1].strip().rstrip(';'))
    source = list(geometry(archive))
    original = json.loads(read(profiles,RELIEF))['rows']
    lookup = json.loads(read(archive,ARCHIVE))['events']
    surface = Surface(tiles)
    candidates = []
    for i,(p,q,_,_) in enumerate(source):
        require(original[i]['index']==i and i<len(lookup))
        current = sites[lookup[i]['station']]
        require((current['long'],current['lat'])==p)
        candidates.append((i,True,dict(point=p)))
        candidates.extend((i,False,v) for v in options(earth,sites,p,q))
    # Sort only for tile reuse. Do not look at smoke labels, brightness, model response or pixels.
    groups = [dict(index=i,others=[]) for i in range(len(source))]
    for i,primary,v in sorted(candidates,key=lambda item:item[2]['point']):
        lo,hi = heights(earth,surface,v['point'],source[i][1])
        if primary:
            require(lo<=original[i]['low'] and hi>=original[i]['high'])
            groups[i].update(low=lo,high=hi)
        else:
            groups[i]['others'].append(dict(v,low=lo,high=hi))
    for row in groups:
        row['others'].sort(key=lambda v:(v['high'],v['meters'],-v['margin'],v['instrument']))
    packet = dict(raw=ARCHIVE,tiles=TILES,relief=RELIEF,site=SITES,rows=groups,**OFFLINE)
    require(out.resolve()==out.absolute() and not out.parent.stat().st_mode&0o077)
    raw = (json.dumps(packet,sort_keys=True,allow_nan=False,separators=(',',':'))+'\n').encode()
    if not out.exists():
        with out.open('xb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    require(out.read_bytes()==raw)
    print(len(groups),len(candidates)-len(groups),sha256(raw).hexdigest())
    for m in (0,50,100,300):
        blocked = [v for v in groups if v['low']>m]
        viable = [v for v in blocked if any(x['high']<=m for x in v['others'])]
        print(m,len(blocked),len(viable),sum(any(x['high']<=m for x in v['others']) for v in groups))


if __name__=='__main__':
    plan(*map(Path,sys.argv[1:]))
