"""Explicit Pyro-SDIS v2 no-smoke controls. No labels inferred from other datasets."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path

from scripts import fire_contrast_source as source
from scripts.fire_external_fetch import save, sha

STAMP='%Y-%m-%dT%H-%M-%S'
# Reserve budget for transient errors and the separate Chilean sequence check.
MAX_PAYLOAD=307_000_000


def moment(r):
    return datetime.strptime(r['date'],STAMP)


def group(r):
    return r['shard'],r['part']


def camera(r):
    return r['partner']+'_'+r['camera']


def site(r):
    return camera(r).rsplit('-',1)[0]


def available(records,positive):
    seen={x['source_date'] for x in positive}
    stations={x['site'] for x in positive}
    rows=[r for r in records if r['blank'] and r['date'][:10] not in seen
          and site(r) in stations]
    for r in rows:
        if (r['image_name']!=camera(r)+'_'+r['date']+'.jpg' or Path(r['image_name']).name!=r['image_name']
                or moment(r).strftime(STAMP)!=r['date']):
            raise ValueError('Inconsistent view, date or filename')
    return rows


def related(rows):
    buckets=defaultdict(list)
    for r in rows:
        buckets[camera(r),r['date'][:10]].append(r)
    for bucket in buckets.values():
        for one in bucket:
            for other in bucket:
                dt=int((moment(one)-moment(other)).total_seconds())
                if 0<dt<=900:
                    yield one,other,dt


def choose(rows,positive,costs,budget):
    """Prioritize the few close pairs then view, date and sample coverage per byte."""
    known={r['partner']+'_'+r['view'] for r in positive}
    grouped=defaultdict(list)
    for r in rows:
        grouped[group(r)].append(r)
    selected=set()
    def remaining():
        return budget-sum(costs[k] for k in selected)
    for a,b,dt in sorted(related(rows),key=lambda pair:abs(pair[2]-300)):
        needed={group(a),group(b)}-selected
        if sum(costs[k] for k in needed)<=remaining():
            selected.update(needed)
    while True:
        picked=[r for k in selected for r in grouped[k]]
        views={camera(r) for r in picked}
        dates={r['date'][:10] for r in picked}
        def rank(k):
            matched=[r for r in grouped[k] if camera(r) in known]
            fresh=len(set(camera(r) for r in matched)-views)
            days=len(set(r['date'][:10] for r in matched)-dates)
            return (40*fresh+days+len(matched))/costs[k],k
        choices=[k for k in grouped if k not in selected and costs[k]<=remaining() and rank(k)[0]>0]
        if not choices:
            break
        selected.add(max(choices,key=rank))
    return sorted(selected)


def annotate(rows,positive):
    known={r['partner']+'_'+r['view'] for r in positive}
    history=defaultdict(list)
    for one,other,dt in related(rows):
        history[one['file']].append(dict(file=other['file'],sha256=other['sha256'],dt=dt,
                                        source_time=other['date'],same_view=True))
    results=[]
    for r in sorted(rows,key=lambda x:x['image_name']):
        refs=sorted(history[r['file']],key=lambda h:h['dt'])
        day=r['date'][:10]
        result=dict(file=r['file'],sha256=r['sha256'],source_time=r['date'],
            timestamp=int((moment(r)-datetime(1970,1,1)).total_seconds()),
            source_date=day,timezone=None,time_basis='source_wall_clock_unknown_offset',
            site=site(r),partner=r['partner'],view=r['camera'],fire_id='negative-'+day,
            group=camera(r)+'_'+day,origin='pyronear/pyro-sdis',revision=source.REVISION,
            published_split=r['shard'].split('-')[0],shard=r['shard'],part=r['part'],row=r['row'],
            same_view_as_positive=camera(r) in known,
            label_basis='publisher_confirmed_no_smoke_v2_false_positive',
            truth=0,history=refs,history_scope='same_view_name_only')
        results.append(result)
    return results


def read_groups(root,rows,selected,seen):
    from PIL import Image
    import io
    images=root/'frames'
    images.mkdir(exist_ok=True)
    decoded=[]
    for idx,(key,part) in enumerate(selected,1):
        payload=source.images(root,key,part)
        for row in rows:
            if group(row)!=(key,part):
                continue
            frame=payload[row['row']]
            raw=frame['bytes']
            if not raw or len(raw)>4_000_000 or (frame['path'] and Path(frame['path']).name!=row['image_name']):
                raise ValueError('Image provenance mismatch')
            with Image.open(io.BytesIO(raw),formats=['JPEG']) as image:
                if not 180_000<=image.width*image.height<=15_000_000:
                    raise ValueError('Unexpected dimensions')
                image.load()
            digest=sha(raw)
            if digest in seen:
                continue
            seen.add(digest)
            name='frames/'+row['image_name']
            if (root/name).is_file():
                if sha((root/name).read_bytes())!=digest:
                    raise ValueError('Existing image mismatch')
            else:
                save(root/name,raw)
            decoded.append(dict(row,file=name,sha256=digest))
        save(root/'status.json',dict(groups_read=idx,groups_total=len(selected),
                                     verified_images=len(decoded),complete=False))
    return decoded


def run(root,external):
    positive_file=external/'inputs.json'
    poshash=sha(positive_file.read_bytes())
    if poshash!=json.loads((external/'lock.json').read_bytes())['files']['inputs.json']:
        raise ValueError('Positive split changed')
    positive=json.loads(positive_file.read_bytes())
    all_rows=source.collect(root)
    rows=available(all_rows,positive)
    costs={}
    for k in source.SHARDS:
        file,_=source.shard(root,k)
        for i in range(file.num_row_groups):
            a,b=source.bounds(file.metadata,i,True)
            costs[k,i]=b-a
    selected=choose(rows,positive,costs,MAX_PAYLOAD)
    save(root/'selection.json',selected)
    seen={f['sha256'] for r in positive for f in [r,*r['history']]}
    n_selected=sum(group(r) in selected for r in rows)
    records=read_groups(root,rows,selected,seen)
    manifest=annotate(records,positive)
    summary=dict(groups=len(selected),raw_no_smoke=1634,eligible=len(rows),
        images=len(records),duplicates=n_selected-len(records),
        camera_dates=len(set(r['group'] for r in manifest)),dates=len(set(r['source_date'] for r in manifest)),
        sites=len(set(r['site'] for r in manifest)),views=len(set(r['view'] for r in manifest)),
        same_view=sum(r['same_view_as_positive'] for r in manifest),
        short_sequences=sum(bool(r['history']) for r in manifest),
        published_split=dict(Counter(r['published_split'] for r in manifest)),complete=True)
    save(root/'manifest.json',manifest)
    save(root/'status.json',summary)
    save(root/'lock.json',dict(revision=source.REVISION,positive_inputs=poshash,
         files={n+'.json':sha((root/(n+'.json')).read_bytes()) for n in ('selection','metadata','manifest','status')}))


if __name__=='__main__':
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('external',type=Path)
    args=parser.parse_args()
    args.directory.mkdir(parents=True,exist_ok=True)
    with (args.directory/'read.lock').open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(args.directory,args.external)
