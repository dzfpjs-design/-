"""Historical water and static-source context for the pre-existing NSW cloud study."""
from collections import defaultdict
from contextlib import ExitStack
import csv
from datetime import date
from math import ceil, floor
import os
from pathlib import Path
import sys

from generic_agents.fire_hsd import _coordinates, _pixel
from scripts import fire_nsw_events as archive
from scripts.fire_nsw_mask import PLAN
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

BASE='https://storage.googleapis.com/global-surface-water/downloads2021/occurrence/'
TILES={
    (140,-20):'d4096e29e8218acf7de11d3420c6c55d2d5c6b18b76732c9b52a02654b129f22',
    (140,-30):'b65d85f16d5ffc69c7d3a21f5f9374a0c436843c17b0b80d5192c9fc54ffe02d',
    (150,-20):'a34c21fe8a933d9049dcc7945e5511df02460824f1201b6c6c7ba2128455b8e1',
    (150,-30):'fd52b2c6a04fa415a1dc829305d541e398ffdbfeca13f6ef3fb297a5302d1103',
}
POLICY=dict(pixels=21,mode='centre',history=2023,static_days=2,occurrence=90,
            majority=50,minimum_known=90,mask_background_only=True)
SCALE=4000


def name(origin):
    lon,lat=origin
    return f'occurrence_{lon}E_{-lat}Sv1_4_2021.tif'


def prior_sources(root):
    pins=verified_json(root/'sources.json',archive.INPUTS)
    file,url=archive.source(POLICY['history'])
    path=archive.check_source(root/'sources',pins,file,url)
    seen=defaultdict(set)
    count=0
    with path.open(encoding='ascii',newline='') as handle:
        rows=csv.reader(handle)
        require(next(rows)==archive.FIELDS,'Unexpected VIIRS schema')
        for row in rows:
            lat,lon=float(row[0]),float(row[1])
            if not (-40<=lat<=-20 and 140<=lon<=160 and row[14]=='2'):
                continue
            stamp=date.fromisoformat(row[5])
            require(stamp.year==2023 and row[7:9]==['N','VIIRS'],'Unexpected static source')
            seen[_pixel(lat,lon)].add(stamp)
            count+=1
    return {k:len(v) for k,v in seen.items()},dict(file=pins[file],rows=count,pixels=len(seen))


def acquire(folder):
    from urllib.request import urlopen
    from scripts.fire_satellite_match import _store
    directory(folder)
    for origin,pin in TILES.items():
        url=BASE+name(origin)
        target=folder/name(origin)
        require(not target.is_symlink(), 'Invalid surface path')
        if target.exists():
            require(digest(target.read_bytes())==pin,'Changed local water image')
            continue
        with urlopen(url,timeout=65) as response:
            require(response.url==url and response.status==200,'Unverified archive redirect')
            content=response.read(45_000_000)
            require(digest(content)==pin,'Unexpected source image')
            _store(target,content)


def open_tiles(stack,folder):
    import rasterio
    from rasterio.transform import from_origin

    data={}
    for loc,pin in TILES.items():
        path=folder/name(loc)
        require(not path.is_symlink() and digest(path.read_bytes())==pin,'Unrecognized water archive')
        src=stack.enter_context(rasterio.open(path,driver='GTiff'))
        require(src.count==1 and src.crs.to_epsg()==4326 and src.width==src.height==40000
                and src.dtypes==('uint8',) and src.transform.almost_equals(from_origin(*loc,1/SCALE,1/SCALE),1e-11),
                'Non-native water grid')
        data[loc]=src
    return data


def rectangle(tiles,left,top,right,bottom,*,origin=(140,-20)):
    """Integer window relative to the geographic upper left corner of the mosaic."""
    west,north=origin
    import numpy as np
    from rasterio.windows import Window
    require(0<=left<right<=80000 and 0<=top<bottom<=80000 and max(right-left,bottom-top)<5000,
            'Footprint outside water archive')
    values=np.full((bottom-top,right-left),254,dtype='uint8')
    for (lon,lat),tile in tiles.items():
        x0=(lon-west)*SCALE
        y0=(north-lat)*SCALE
        x,y=max(left,x0),max(top,y0)
        end,stop=min(right,x0+40000),min(bottom,y0+40000)
        if x<end and y<stop:
            values[y-top:stop-top,x-left:end-left]=tile.read(1,window=Window(x-x0,y-y0,end-x,stop-y))
    require(not np.any((values>100)&(values!=255)), 'Missing tile or unknown water code')
    return values


def status(total,valid,wet,days):
    require(0<=wet<=valid<=total and total>0 and type(days) is int and days>=0,'Invalid footprint counts')
    if 100*valid<POLICY['minimum_known']*total:
        water='incomplete'
    elif 100*wet>=POLICY['majority']*valid:
        water='majority'
    elif wet:
        water='partial'
    else:
        water='none'
    static=days>=POLICY['static_days']
    return dict(total=total,known=valid,frequent=wet,water=water,static_days=days,static=static,
                exclude=static or water in ('majority','incomplete'))


def footprint(tiles,center,prior,*,origin=(140,-20)):
    import numpy as np
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    x,y=center
    cells=[(i,j) for j in range(y-10,y+11) for i in range(x-10,x+11)]
    nodes={(i,j):_coordinates(i-.5,j-.5)[::-1] for j in range(y-10,y+12) for i in range(x-10,x+12)}
    lon,lat=zip(*nodes.values(),strict=True)
    west,north=origin
    left,right=floor((min(lon)-west)*SCALE),ceil((max(lon)-west)*SCALE)
    top,bottom=floor((north-max(lat))*SCALE),ceil((north-min(lat))*SCALE)
    values=rectangle(tiles,left,top,right,bottom,origin=origin)
    transform=from_origin(west+left/SCALE,north-top/SCALE,1/SCALE,1/SCALE)
    def polygon(i,j):
        ring=[nodes[t] for t in [(i,j),(i+1,j),(i+1,j+1),(i,j+1),(i,j)]]
        return dict(type='Polygon',coordinates=[ring])
    ids=rasterize(((polygon(*cell),index) for index,cell in enumerate(cells,1)),
                  out_shape=values.shape,transform=transform,all_touched=False,dtype='uint16')
    def counts(pixels):
        return np.bincount(pixels.ravel(),minlength=len(cells)+1).tolist()[1:]
    total=counts(ids)
    valid=counts(ids[values<=100])
    wet=counts(ids[(values>=POLICY['occurrence']) & (values<=100)])
    return [status(n,v,w,prior.get(cell,0)) for n,v,w,cell in zip(total,valid,wet,cells,strict=True)]


def build(root,cloud,folder):
    plan=verified_json(cloud/'selection.json',PLAN)
    points=sorted({(row['x'],row['y']) for group in plan['slots'].values() for row in group.values()})
    require(all(row['slot'][:4]>'2023' for group in plan['slots'].values() for row in group.values()),
            'Surface information must precede every observation')
    prior,sources=prior_sources(root)
    out=directory(folder/'footprints')
    pins={}
    with ExitStack() as stack:
        tiles=open_tiles(stack,folder)
        for n,point in enumerate(points,1):
            key='%d-%d'%point
            path=out/(key+'.json')
            values=footprint(tiles,point,prior)
            publish(path,dict(point=point,policy=POLICY,cells=values))
            pins[key]=digest(path.read_bytes())
            if n%50==0:
                print(n,'of',len(points),flush=True)
    publish(folder/'surface.json',dict(acceptance=False,field_evidence=False,plan=PLAN,policy=POLICY,
            pages=pins,static_sources=sources,tiles={name(k):v for k,v in TILES.items()}))
    print(digest((folder/'surface.json').read_bytes()),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    require(len(sys.argv)==4 or sys.argv[4:]==['--download'],'Supply HSD, cloud and surface directories')
    if len(sys.argv)==5:
        acquire(Path(sys.argv[3]))
    build(*map(Path,sys.argv[1:4]))
