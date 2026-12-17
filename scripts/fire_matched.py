"""Same-product, view- and time-matched controls, isolated from earlier French dates."""
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
import io
import json
from pathlib import Path
import argparse

from scripts import fire_contrast_source as source
from scripts.fire_external_fetch import save,sha

STAMP='%Y-%m-%dT%H-%M-%S'
WINDOW=90*60
PIN='1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'


def old(root):
    """Never reuse any prior date, filename, binary digest or decoded RGB."""
    first=root/'外部烟羽'
    extra=root/'追加日期'
    controls=root/'外部干扰'
    dates=set()
    old_paths=set()
    if sha((controls/'manifest.json').read_bytes())!=PIN:
        raise ValueError('Unexpected old negative split')
    for folder,manifest in ((first,'inputs.json'),(controls,'manifest.json')):
        for row in json.loads((folder/manifest).read_bytes()):
            dates.add(row['source_date'])
            for frame in [row,*row['history']]:
                old_paths.add(folder/frame['file'])
    for group in json.loads((extra/'dates.json').read_bytes()):
        dates.add(group['day'])
        for _,stem in group['images']:
            old_paths.add(extra/'frames'/(stem+'.jpg'))
    if len(dates)!=306 or len(old_paths)!=1124:
        raise ValueError('Earlier French sample inventory changed')
    return dates,old_paths


def pairs(rows,dates,names,window=WINDOW):
    """Source civil time only: no unverified timezone or inferred ignition date."""
    bins=defaultdict(lambda:([],[]))
    for row in rows:
        if row['partner'] not in ('sdis-07','sdis-12','sdis-77','force-06'):
            continue
        if row['date'][:10] in dates or row['image_name'] in names:
            continue
        dt=datetime.strptime(row['date'],STAMP)
        if not 8<=dt.hour<18:
            continue
        if row['image_name']!=row['partner']+'_'+row['camera']+'_'+row['date']+'.jpg':
            raise ValueError('Frame identity mismatch')
        bins[row['partner'],row['camera'],row['shard'].split('-')[0]][row['blank']].append((dt,row))
    edges=[]
    for pos,neg in bins.values():
        for t,x in pos:
            for u,y in neg:
                gap=abs((t.replace(year=u.year,month=u.month,day=u.day)-u).total_seconds())
                if t.date()==u.date() or gap>window:
                    continue
                season=abs((t.replace(year=2024).date()-u.replace(year=2024).date()).days)
                edges.append(dict(a=x,b=y,seconds=int(gap),year_match=t.year==u.year,
                    calendar_gap=min(season,366-season),days=abs((t.date()-u.date()).days)))
    return edges


def rank(edge):
    """Prefer same-season, close-clock pairs; no pixel, label size or prediction involved."""
    seconds=edge['seconds']
    return (int(seconds<=3600 and edge['calendar_gap']<=60),int(seconds<=3600),
            int(edge['calendar_gap']<=60),int(edge['year_match']),-seconds,-edge['days'])


def matched(edges):
    """Exact date-disjoint maximum matching on the small surviving civil-date graph."""
    best={}
    for edge in sorted(edges,key=lambda v:(v['a']['image_name'],v['b']['image_name'])):
        key=tuple(sorted([edge[x]['date'][:10] for x in ('a','b')]))
        if key not in best or rank(edge)>rank(best[key]):
            best[key]=edge

    @lru_cache(None)
    def visit(keys):
        if not keys:
            return (0,)*7,()
        degree=defaultdict(int)
        for a,b in keys:
            degree[a]+=1
            degree[b]+=1
        stop=max(sorted(degree),key=degree.get)
        score,path=visit(tuple(key for key in keys if stop not in key))
        for key in keys:
            if stop not in key:
                continue
            prev,chosen=visit(tuple(k for k in keys if set(k).isdisjoint(key)))
            value=tuple(a+b for a,b in zip((1,*rank(best[key])),prev))
            if value>score:
                score,path=value,(key,*chosen)
        return score,path
    return [best[k] for k in visit(tuple(sorted(best)))[1]]


def pixels(raw):
    from PIL import Image
    if not raw or len(raw)>5_000_000:
        raise ValueError('Unexpected file size')
    with Image.open(io.BytesIO(raw),formats=['JPEG']) as img:
        if not 180_000<=img.width*img.height<=16_000_000:
            raise ValueError('Image dimensions')
        return sha(str(img.size).encode()+img.convert('RGB').tobytes()),img.size


def verify_prior(paths):
    raw_ids,pixel_ids=set(),set()
    for p in sorted(paths):
        data=p.read_bytes()
        raw_ids.add(sha(data))
        pixel_ids.add(pixels(data)[0])
    return raw_ids,pixel_ids


def copy_ranges(prior,out):
    """Read prior verified range cache; never allow the source reader to write there."""
    dst=out/'pieces'
    dst.mkdir(exist_ok=True)
    for part in sorted((prior/'pieces').glob('*.bin')):
        if part.stat().st_size>25_000_000:
            raise ValueError('Unbounded input')
        cached=dst/part.name
        if cached.exists():
            continue
        data=part.read_bytes()
        if sha(data)!=part.with_suffix('.sha256').read_text():
            raise ValueError('Invalid prior range')
        if len(data)<=1_000_000:
            save(cached,data)
            save(cached.with_suffix('.sha256'),sha(data).encode())


def bootstrap(parent,out):
    prior=parent/'外部干扰'
    copy_ranges(prior,out)
    source.LIMIT=360_000_000
    rows=source.collect(out)
    old_digest=json.loads((prior/'lock.json').read_bytes())['files']['metadata.json']
    if sha((out/'metadata.json').read_bytes())!=old_digest:
        raise ValueError('Pyro-SDIS inventory changed')
    dates,paths=old(parent)
    pool=pairs(rows,dates,{p.name for p in paths})
    selected=matched(pool)
    return paths,pool,selected


def wider(parent,out,fixed):
    rows=json.loads((out/'metadata.json').read_bytes())
    dates,paths=old(parent)
    pool=pairs(rows,dates,{p.name for p in paths},10*3600)
    reserved={e[attr]['image_name'] for e in fixed for attr in ('a','b')}
    return [e for e in pool if e['a']['image_name'] not in reserved
            and e['b']['image_name'] not in reserved], pool


def fetch_groups(parent,out,pool):
    selected=sorted({(e[k]['shard'],e[k]['part']) for e in pool for k in ('a','b')})
    prior=parent/'外部干扰'/'pieces'
    costs=0
    for key,part in selected:
        data,_=source.shard(out,key)
        low,high=source.bounds(data.metadata,part,True)
        name=f'{key}.{low}-{high}.bin'
        here=out/'pieces'/name
        if not here.exists() and (prior/name).exists():
            raw=(prior/name).read_bytes()
            if sha(raw)!=(prior/name).with_suffix('.sha256').read_text():
                raise ValueError('Previous range checksum mismatch')
            save(here,raw)
            save(here.with_suffix('.sha256'),sha(raw).encode())
        if not here.exists():
            costs+=high-low
    spent=out/'budget.json'
    if costs+(json.loads(spent.read_bytes()) if spent.exists() else 0)>source.LIMIT:
        raise ValueError('Initial cost exceeds available budget')
    for i,(key,part) in enumerate(selected):
        data,_=source.shard(out,key)
        low,high=source.bounds(data.metadata,part,True)
        source.piece(out,key,low,high)
        save(out/'fetch.status.json',dict(groups=len(selected),done=i+1))
    return selected


def extend(edges):
    """One-to-one matching. Dates may recur across pairs, but images cannot recur."""
    choices=defaultdict(list)
    for e in sorted(edges,key=rank,reverse=True):
        choices[e['b']['image_name']].append(e)
    assignments={}
    def find(b,visited):
        for edge in choices[b]:
            a=edge['a']['image_name']
            if a in visited:
                continue
            visited.add(a)
            if a not in assignments or find(assignments[a]['b']['image_name'],visited):
                assignments[a]=edge
                return True
        return False
    for b in sorted(choices,key=lambda img:(len(choices[img]),img)):
        find(b,set())
    return list(assignments.values())


def parse_boxes(text):
    import math
    boxes=[]
    for line in text.strip().splitlines():
        tag,*values=line.split()
        if tag!='0' or len(values)!=4:
            raise ValueError('Not a v2 smoke label')
        x,y,w,h=map(float,values)
        box=(x-w/2,y-h/2,x+w/2,y+h/2)
        if (w<=0 or h<=0 or not all(math.isfinite(v) and -.00001<=v<=1.00001 for v in box)):
            raise ValueError('Invalid v2 coordinates')
        boxes.append([max(0.,min(1.,v)) for v in box])
    return boxes


def available(out,groups,edges,prior):
    from PIL import Image
    old_bytes,old_pixels=verify_prior(prior)
    lookup={(e[k]['shard'],e[k]['part'],e[k]['row']):e[k] for e in edges for k in ('a','b')}
    reservoir={}
    rejected=set()
    pixel_to_name={}
    for key,i in groups:
        file,src=source.shard(out,key)
        low,high=source.bounds(file.metadata,i)
        src.fields.append((low,source.piece(out,key,low,high)))
        tags=file.read_row_group(i,columns=source.COLUMNS,use_threads=False).to_pylist()
        for j,frame in enumerate(source.images(out,key,i)):
            idx=key,i,j
            if idx not in lookup:
                continue
            rec=lookup[idx]
            tag=tags[j]
            name=rec['image_name']
            if (any(rec[k]!=tag[k] for k in source.COLUMNS if k!='annotations')
                    or (frame['path'] and Path(frame['path']).name!=name)):
                raise ValueError('Parquet image/annotation mismatch')
            boxes=parse_boxes(tag['annotations'])
            if bool(boxes)==rec['blank']:
                raise ValueError('V2 label mismatch')
            raw=frame['bytes']
            digest=sha(raw)
            pixel_hash,size=pixels(raw)
            if digest in old_bytes or pixel_hash in old_pixels:
                rejected.add(name)
                continue
            if pixel_hash in pixel_to_name:
                rejected.update([name,pixel_to_name[pixel_hash]])
                continue
            pixel_to_name[pixel_hash]=name
            with Image.open(io.BytesIO(raw)) as img:
                compression=sha(json.dumps(img.quantization,sort_keys=True).encode())
            reservoir[name]=(rec,digest,boxes,raw,size,compression)
    if len(reservoir.keys()|rejected)!=len(lookup):
        raise ValueError('Missing image')
    return {n:item for n,item in reservoir.items() if n not in rejected},rejected


def geometry(first,second):
    import cv2
    import numpy as np
    from generic_agents.smoke_fixed_view import camera_view,same_background
    cv2.setNumThreads(1)
    def view(raw):
        pixels=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
        return camera_view(None,pixels)
    return bool(same_background(view(first),view(second)))


def publish(out,reservoir,groups,old_dates):
    records,answers=[],[]
    (out/'frames').mkdir(exist_ok=True)
    used=set()
    for split,items in groups.items():
        for item in items:
            names=([item[k]['image_name'] for k in ('a','b')] if split!='pool' else [item])
            pair=sha('|'.join(sorted(reservoir[name][1] for name in names)).encode())[:20]
            if not used.isdisjoint(names):
                raise ValueError('Image assigned twice')
            used.update(names)
            info={}
            if len(names)==2:
                first,second=[reservoir[name] for name in names]
                info={'pair_gap_seconds':item['seconds'],'capture_days_apart':item['days'],
                    'season_gap_days':item['calendar_gap'],'same_capture_year':item['year_match'],
                    'same_resolution':first[4]==second[4],'same_quantization':first[5]==second[5],
                    'same_background':geometry(first[3],second[3])}
            for n in names:
                r,digest,boxes,raw,size,_=reservoir[n]
                f='frames/'+digest+'.jpg'
                if (out/f).exists():
                    if sha((out/f).read_bytes())!=digest:
                        raise ValueError('Frame mismatch')
                else:
                    save(out/f,raw)
                dt=datetime.strptime(r['date'],STAMP)
                if r['date'][:10] in old_dates:
                    raise ValueError('Used civil date')
                frame=dict(group=pair,split=split,file=f,sha256=digest)
                records.append(dict(**frame,digest=digest,source_date=r['date'][:10],source_time=r['date'],
                    timezone=None,time_basis='source_wall_clock_unknown_offset',
                    timestamp=int((dt-datetime(1970,1,1)).total_seconds()),
                    site=r['partner']+'_'+r['camera'].rsplit('-',1)[0],partner=r['partner'],
                    view=r['camera'],width=size[0],height=size[1],published_split=r['shard'].split('-')[0],
                    origin='pyronear/pyro-sdis',revision=source.REVISION,**info))
                answers.append(dict(**frame,truth=int(bool(boxes)),boxes=boxes,bbox=boxes[0] if boxes else None,
                    source_name=n,shard=r['shard'],part=r['part'],row=r['row']))
    order=lambda r:sha(('matched-v1|'+r['sha256']).encode())
    save(out/'inputs.json',sorted(records,key=order))
    save(out/'labels.json',sorted(answers,key=order))
    return records


def run(parent,out):
    paths,strict,fixed=bootstrap(parent,out)
    _,all_edges=wider(parent,out,fixed)
    chunks=fetch_groups(parent,out,all_edges)
    reservoir,excluded=available(out,chunks,all_edges,paths)
    def valid(edge):
        return all(edge[k]['image_name'] in reservoir for k in ('a','b'))
    if excluded:
        fixed=matched([edge for edge in strict if valid(edge)])
    wide,_=wider(parent,out,fixed)
    extra=extend([e for e in wide if valid(e)])
    reserved={edge[k]['image_name'] for edge in fixed+extra for k in ('a','b')}
    pool=sorted(set(reservoir)-reserved)
    prior_dates,_=old(parent)
    groups=dict(matched=fixed,extended=extra,pool=pool)
    records=publish(out,reservoir,groups,prior_dates)
    previous=[parent/'外部烟羽'/'inputs.json', parent/'追加日期'/'dates.json', parent/'外部干扰'/'manifest.json']
    save(out/'lock.json',dict(revision=source.REVISION,protocol='matched-v1',
        files={k:sha((out/k).read_bytes()) for k in ('inputs.json','labels.json','metadata.json')},
        prior={str(f.relative_to(parent)):sha(f.read_bytes()) for f in previous},
        sources={f.name:sha(f.read_bytes()) for f in (Path(__file__),Path(source.__file__))},
        records=len(records),prior_dates=len(prior_dates),prior_images=len(paths),excluded_duplicates=len(excluded),
        strict_pairs=len(fixed),extended_pairs=len(extra),pool_images=len(pool)))


if __name__=='__main__':
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('parent',type=Path)
    parent=parser.parse_args().parent
    out=parent/'同源复测'
    out.mkdir(parents=True,exist_ok=True)
    with (out/'read.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(parent,out)
