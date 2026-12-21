"""Obtain and re-read a fixed set of native CMSK cells on the same H08/H09 scans."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from math import ceil
from multiprocessing import get_context
import os
from pathlib import Path
import sys

from scripts.fire_cloud_sources import BLOCK, CloudFile
from scripts.fire_h09_visibility import CLASSES, collocate
from scripts.fire_nsw_archive import directory, require
from scripts.fire_nsw_mask_source import HANDOVER, RESULTS, parse, read_bytes, selection
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_satellite_match import _store

PLAN='7523358dadcd6ba20302707f9ab7c556f31825500fd29fb6c13bc56dac008281'
INDEX='2d606a8add31f095cab9603d2108a91dcd9ac225b6fedc7bd53ef0322f26755a'
FIELDS=('Latitude','Longitude','CloudMask','CloudMaskQualFlag','CloudProbability')


class Product(CloudFile):
    def __init__(self, directory, item, online):
        self.root=directory
        self.item=item
        self.size=item['size']
        self.offset=0
        self.online=online
        self.blocks={}
        self.hashes={}

    def _block(self,start):
        if start in self.blocks:
            return self.blocks[start]
        require(0<=start<self.size and start%BLOCK==0 and len(self.blocks)<150, 'Invalid read window')
        end=min(self.size-1,start+BLOCK-1)
        paths=list(self.root.glob(str(start)+'-*.bin'))
        require(len(paths)<=1,'Overlapping cache entries')
        if not paths:
            require(self.online,'Missing pinned page')
            data=read_bytes(self.item['url'],end-start+1,
                            {'Range':f'bytes={start}-{end}','If-Match':self.item['etag']},self.size)
            path=self.root/(str(start)+'-'+digest(data)+'.bin')
            _store(path,data)
        else:
            path=paths[0]
            require(not path.is_symlink() and path.stat().st_size==end-start+1,'Inconsistent page')
            data=path.read_bytes()
        hashed=digest(data)
        require(path.name==str(start)+'-'+hashed+'.bin','Corrupt cloud product page')
        self.blocks[start]=data
        self.hashes[str(start)]=hashed
        return data


def coverage(item,start,end):
    # NetCDF records full seconds. The object key carries tenths of a second.
    # One second can straddle the rounding boundary. Use only their intersection.
    text=item['url'].rsplit('/',1)[-1].split('_s',1)[1].split('_e',1)[0]
    named_start=datetime.strptime(text,'%Y%m%d%H%M%S%f').replace(tzinfo=timezone.utc)
    named_end=datetime.fromisoformat(item['end'])
    for internal,named in ((start,named_start),(end,named_end)):
        require(internal.microsecond==0 and 0<=(named-internal).total_seconds()<=1,'Filename clock mismatch')
    first,last=max(start,named_start),min(end,named_end)
    require(first<last,'No common scan time')
    return first,last


def classify(row,values,start,end,created):
    lat,lon,code,flag,prob=values
    info=collocate(row,start,end,lat,lon,code,flag,prob)
    delay=ceil((created-datetime.fromisoformat(row['observed_at'])).total_seconds())
    require(created>=end and delay>=0,'Product created before observation')
    return dict(slot=row['slot'],satellite=row['satellite'],lag_s=delay,**info)


def extract(job):
    import h5py
    folder,key,entry,rows,download=job
    raw=(folder/'catalog'/(key+'.xml')).read_bytes()
    require(digest(raw)==entry['index'] and parse(key,raw)==entry['product'], 'Different satellite index')
    item=entry['product']
    out=directory(folder/'pages'/key)
    with Product(out,item,download) as obj, h5py.File(obj,'r') as handle:
        require(handle.attrs['satellite_name']==('Himawari-'+key[0]).encode()
                and handle.attrs['title']==b'AHI-CMSK','Incorrect satellite or product')
        start,end=[datetime.fromisoformat(handle.attrs[f'time_coverage_{k}'].decode()) for k in ('start','end')]
        start,end=coverage(item,start,end)
        created=datetime.fromisoformat(item['created'])
        require(all(isinstance(handle.get(n,getlink=True),h5py.HardLink) for n in FIELDS),'External fields')
        fields=[handle[n] for n in FIELDS]
        require(all(t.shape==(5500,5500) and t.dtype.kind in 'fiu' and not t.is_virtual and not t.external
                    for t in fields),'Wrong mask dimensions or storage')
        require(tuple(fields[2].attrs['flag_meanings'].decode().split())==CLASSES
                and list(fields[2].attrs['flag_values'])==[0,1,2,3], 'Unexpected cloud classes')
        def read(row):
            loc=row['y']-1,row['x']-1
            return classify(row,[field[loc].item() for field in fields],start,end,created)
        results={k:read(row) for k,row in rows.items()}
    return key,results,obj.hashes


def replay(root,folder,download=False):
    data=verified_json(folder/'selection.json',PLAN)
    sources=verified_json(folder/'inventory.json',INDEX)
    requested=selection(root)
    require(requested==data['slots'] and sources['plan']==PLAN and requested.keys()==sources['entries'].keys()
            and all(e['product'] is not None for e in sources['entries'].values()),'Incomplete plans')
    directory(folder/'pages')
    results,pages,errors={},{},[]
    with ProcessPoolExecutor(8,mp_context=get_context('spawn')) as pool:
        jobs={pool.submit(extract,(folder,k,sources['entries'][k],v,download)):k for k,v in requested.items()}
        for task in as_completed(jobs):
            try:
                key,group,blocks=task.result()
            except Exception as exc:
                errors.append((jobs[task],exc))
                if len(errors)<=3:
                    print(jobs[task],type(exc).__name__,str(exc)[:110],flush=True)
                continue
            require(group.keys()==requested[key].keys() and not results.keys() & group.keys(),'Unmatched cells')
            results.update(group)
            pages[key]=blocks
            if len(pages)%10==0 or len(pages)==1:
                print(len(pages),'of',len(jobs),'scans',len(results),'cells',flush=True)
    if errors:
        raise ValueError(f'Cannot verify {len(errors)} product(s)') from errors[0][1]
    require(pages.keys()==requested.keys() and len(results)==319,'Missing products')
    publish(folder/'blocks.json',dict(inventory=INDEX,scans=pages))
    publish(folder/'masks.json',dict(acceptance=False,field_evidence=False,comparison=RESULTS['later'],
            handover=HANDOVER,blocks=digest((folder/'blocks.json').read_bytes()),records=results))
    print(digest((folder/'masks.json').read_bytes()),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    replay(Path(sys.argv[1]),Path(sys.argv[2]),'--download' in sys.argv)
