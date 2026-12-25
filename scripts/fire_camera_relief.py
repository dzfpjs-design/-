"""Screen the *geometry* of the sealed camera archive. No media or onset labels are opened."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from functools import lru_cache

ARCHIVE = "7aaa621794986c1a34f7780cedcab4a79cbc44a004e220bbad39a182bc438bf6"
TILES = "06543ccac8ef66775bd9cd4950a5b9fe10391d20c3f3c9c58ac3c0a263f206ba"
GRID = 3600
RADIUS = 6371008.8
STEP = 15
LEVELS = (0, 50, 100, 300)
OFFLINE = dict(acceptance=False, field_evidence=False, training=False)


def require(value):
    if not value:
        raise ValueError("Camera geometry, input identity or surface coverage cannot be verified")


def read(path, pin):
    require(path.resolve()==path.absolute() and path.is_file())
    raw = path.read_bytes()
    require(sha256(raw).hexdigest()==pin)
    return raw


def geometry(path, pin=ARCHIVE):
    catalog = json.loads(read(path,pin))
    rows = catalog['events']
    require(catalog['eligibility'] is False and len(rows)==113)
    require(len({r['irwin'] for r in rows})==len({r['sha256'] for r in rows})==len(rows))
    require(len(set(catalog['blocks'].values()))==41)
    for row in rows:
        require(row['acceptance'] is False and row['field_evidence'] is False
                and row['visible_smoke'] is None and row['first_visible'] is None)
        p = (row['station_lon'],row['station_lat'])
        q = (row['lon'],row['lat'])
        require(all(-124 <= x <= -115 and 31 <= y <= 39 for x,y in [p,q]))
        yield p,q,bool(catalog['contexts'][row['irwin']]['other']),row['distance_km']


def tile_name(south,west):
    return f'Copernicus_DSM_COG_10_N{south:02d}_00_W{-west:03d}_00_DEM.tif'


class Surface:
    latitudes = (31, 39)

    def manifest(self, root):
        pins = json.loads(read(root/'tiles.json',TILES))
        require(len(pins)==12)
        return pins

    def __init__(self,root):
        self.root = root
        self.pins = self.manifest(root)
        self.used = set()
        self.tile = lru_cache(maxsize=7)(self._load)

    def _load(self,south,west):
        import rasterio
        import numpy as np
        from rasterio.io import MemoryFile
        name = tile_name(south,west)
        require(name in self.pins)
        raw = read(self.root/name,self.pins[name])
        with MemoryFile(raw) as f, f.open() as grid:
            require(grid.driver=='GTiff' and grid.crs.to_epsg()==4326 and grid.count==1
                    and grid.width==grid.height==GRID and grid.dtypes==('float32',)
                    and grid.tags().get('AREA_OR_POINT')=='Point' and grid.nodata is None)
            require(np.allclose(grid.xy(0,0),(west,south+1),atol=1e-9,rtol=0)
                    and np.allclose(grid.xy(GRID-1,GRID-1),(west+1-1/GRID,south+1/GRID),
                                    atol=1e-9,rtol=0)
                    and grid.transform.b==grid.transform.d==0)
            z = grid.read(1)
        self.used.add(name)
        return z

    def nodes(self,gx,gy):
        # Copernicus COGs include the north and west edges. Round negative
        # longitudes down, not towards zero. Zero elevation is valid.
        import numpy as np
        south,west = (gy-1)//GRID,gx//GRID
        result = np.empty(gx.shape,dtype='float64')
        for k in np.unique(1000*south+west):
            sy = int((k+500)//1000)
            wx = int(k-1000*sy)
            mask = (south==sy)&(west==wx)
            result[mask] = self.tile(sy,wx)[(sy+1)*GRID-gy[mask],gx[mask]-wx*GRID]
        require(np.isfinite(result).all() and result.min()>=-500 and result.max()<=5000)
        return result

    def heights(self,x,y):
        import numpy as np
        require(np.isfinite(x).all() and np.isfinite(y).all()
                and x.min()>=-124 and x.max()<=-115
                and y.min()>=self.latitudes[0] and y.max()<=self.latitudes[1])
        a,b = x*GRID,y*GRID
        gx,gy = np.floor(a).astype('int64'),np.floor(b).astype('int64')
        u,v = a-gx,b-gy
        return ((1-u)*((1-v)*self.nodes(gx,gy)+v*self.nodes(gx,gy+1))
                + u*((1-v)*self.nodes(gx+1,gy)+v*self.nodes(gx+1,gy+1)))


def minimum(z,length,camera_height,radius):
    """Height above the destination surface needed to clear the sampled line."""
    import numpy as np
    require(z.ndim==1 and len(z)>2 and np.isfinite(z).all() and 0<length<=60000
            and camera_height>0 and radius>0)
    u = np.arange(1,len(z)-1,dtype=float)/(len(z)-1)
    curvature = u*(1-u)*length**2/(2*radius)
    residual = z[1:-1] + curvature - ((1-u)*(z[0]+camera_height)+u*z[-1])
    heights = residual/u
    j = int(heights.argmax())
    return max(0.,float(heights[j])),float(length*u[j]) if heights[j]>0 else None


def variants(earth,point,offset):
    return [point]+[earth.fwd(*point,bearing,offset)[:2] for bearing in (0,90,180,270)]


def profile(earth,surface,start,end):
    import numpy as np
    _,_,length = earth.inv(*start,*end)
    require(100 < length <= 60000)
    count = math.ceil(length/STEP)
    points = np.array([start,*earth.npts(*start,*end,count-1),end])
    return length,surface.heights(points[:,0],points[:,1])


def evaluate(earth,surface,start,end,other,distance):
    # Coordinate and camera-height perturbations are sensitivity tests, not
    # estimates of the actual mounting height or incident location error.
    heights = []
    for p in variants(earth,start,30):
        for q in variants(earth,end,150):
            length,z = profile(earth,surface,p,q)
            if p==start and q==end:
                require(abs(length-distance*1000)<max(25,length*.01))
                mid,at = minimum(z,length,15,RADIUS)
                main = dict(length_m=round(length,1),obstacle_m=round(at,1) if at else None,
                            surface_m=[round(float(z[i]),1) for i in (0,-1)],samples=len(z),
                            at_15m=mid)
            # The target requirement is monotone in both camera height and
            # effective radius. These are the extrema at each pair of points.
            heights.extend((minimum(z,length,5,RADIUS)[0],minimum(z,length,30,RADIUS*4/3)[0]))
    return dict(**main,low=min(heights),high=max(heights),other_registered=other)


def summarize(rows):
    levels = {}
    for m in LEVELS:
        high = [r for r in rows if r['low']>m]
        low = [r for r in rows if r['high']<=m]
        levels[m] = dict(blocked=len(high),no_intersection=len(low),
                         sensitive=len(rows)-len(high)-len(low),
                         center_blocked=sum(r['at_15m']>m for r in rows),
                         blocked_with_other=sum(r['other_registered'] for r in high))
    return levels


def run(archive,tiles,out):
    from pyproj import Geod
    from tempfile import NamedTemporaryFile
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    require(out.resolve()==out.absolute() and not out.stat().st_mode&0o077)
    earth = Geod(ellps='WGS84')
    inputs = list(geometry(archive))
    surface = Surface(tiles)
    require(sum(int(v[2]) for v in inputs)==61)
    pin = sha256(Path(__file__).read_bytes()).hexdigest()
    # Persist progress privately and atomically, including all original
    # indices. Do not release a partial or reassigned cohort as a result.
    rows = []
    for i in sorted(range(len(inputs)),key=lambda k:inputs[k][0]):
        rows.append(dict(index=i,**evaluate(earth,surface,*inputs[i])))
        if len(rows)%10==0:
            with NamedTemporaryFile('w',dir=out,delete=False) as fd:
                json.dump(dict(count=len(rows),program=pin,**OFFLINE),fd)
            os.replace(fd.name,out/'progress.json')
    require(surface.used==set(surface.pins))
    rows.sort(key=lambda v:v['index'])
    result = dict(raw=ARCHIVE,tiles=TILES,program=pin,interval_m=STEP,summary=summarize(rows),
                  rows=rows,**OFFLINE)
    raw = (json.dumps(result,allow_nan=False,sort_keys=True,separators=(',',':'))+'\n').encode()
    target = out/'profiles.json'
    require(not target.is_symlink())
    if not target.exists():
        with NamedTemporaryFile(dir=out,delete=False) as fd:
            fd.write(raw)
            fd.flush()
            os.fsync(fd.fileno())
        try:
            os.link(fd.name,target)
        finally:
            Path(fd.name).unlink()
    require(target.read_bytes()==raw)
    (out/'progress.json').unlink(missing_ok=True)
    print(len(rows),sha256((out/'profiles.json').read_bytes()).hexdigest())
    print(json.dumps(result['summary']))


if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
