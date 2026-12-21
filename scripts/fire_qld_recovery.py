"""An extra development-only sequence for exercising recovery, never used in scores."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from pathlib import Path
import os
import sys

from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

DEV = '95be7582c8b5e179bb060fe57acf2a671e38a82d411c87668eda1506db57f5cf'
FIRST = datetime.fromisoformat('2023-04-03T13:00:00+00:00')
SLOTS = tuple(FIRST+timedelta(minutes=i) for i in range(0,141,10))
POINT = dict(latitude=-25.88988,longitude=151.70514)


def names():
    from scripts.fire_qld_panels import band_file
    return dict(band_file(t,band,8) for t in SLOTS for band in (7,13))


def recover(root,download=False):
    from scripts.fire_qld_panels import satellite
    from scripts.fire_qld_polar import OFFLINE
    source = verified_json(root/'development/scans.json',DEV)['files']
    folder = directory(root/'recovery')
    urls = names()

    def one(k):
        parent = root/'development' if k in source else folder
        p = parent/k
        require(p.resolve()==p.absolute() and not (parent/(k+'.source')).is_symlink(),'Unsafe segment')
        if k in source and source[k] is None:
            require(not p.exists(),'Unfrozen data')
            return None
        require(download or p.is_file(),'Missing cached segment')
        sha = satellite.fetch(parent,k,urls[k])
        require(sha and (k not in source or sha==source[k]),'Changed development segment')
        return sha

    with ThreadPoolExecutor(3) as pool:
        files = dict(zip(urls,pool.map(one,urls),strict=True))
    publish(folder/'sequence.json',dict(source=DEV,files=files,**OFFLINE))
    print(digest((folder/'sequence.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    require(sys.argv[2:] in ([],['--download']), 'Unexpected arguments')
    recover(Path(sys.argv[1]),bool(sys.argv[2:]))
