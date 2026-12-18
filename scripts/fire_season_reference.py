"""Minute-by-minute offline replay through the unaltered two-detector decision path."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime,timezone
from pathlib import Path
import argparse
import json
import os

from scripts import fire_feature_maps as maps, fire_season_cache as data
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_plume_inputs import partition

# Mirrors the live detector's entire bounded view history. No cross-day or cross-site context.
MEMORY=32


def clip(folder,rows,keep,plan,file):
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_visibility import inspect_frames
    keys=[r['digest'] for r in rows]
    if file.exists():
        cached=json.loads(file.read_bytes())
        if (cached['plan']!=plan or cached['input']!=keys or
                [v['key'] for v in cached['rows']]!=keys[keep:] or
                cached['check']!=maps.digest(json.dumps(cached['rows'],sort_keys=True).encode())):
            raise ValueError('Damaged detector checkpoint')
        return cached['rows']
    model=load_detector('cpu')
    if (model.primary.digest,model.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Different weights')
    result=[]
    for index,r in enumerate(rows):
        raw=maps.checked(folder/r['file'],r['digest'])
        t=datetime.fromtimestamp(r['stamp'],timezone.utc)
        pred=model.analyze(raw,captured_at=t,scope_id='archive',source_id=r['site'],view_id=r['group'])
        if pred['secondary_score'] is None:
            raise ValueError('Secondary detector failed')
        if index>=keep:
            inspect_frames([pred],[(t,raw)])
            result.append(dict(key=r['digest'],base=pred['follow_up_box'],alarm=pred['alarm'],
                score=pred['smoke_probability'],aux=pred['secondary_score'],issue=pred['observation_issue'],
                visibility=pred['visibility']))
    maps.seal(file,dict(plan=plan,input=keys,rows=result,
                        check=maps.digest(json.dumps(result,sort_keys=True).encode())))
    return result


def windows(seq):
    for i in range(0,len(seq),180):
        start=max(0,i-MEMORY)
        yield seq[start:i+180],i-start


def run(folder,roles,workers):
    import cv2,onnxruntime
    from generic_agents import smoke_detector,smoke_fixed_view,smoke_sequence,fire_visibility
    dest=folder/'双模型'
    sources=[maps.digest(Path(m.__file__).read_bytes()) for m in
             (smoke_detector,smoke_fixed_view,smoke_sequence,fire_visibility)]
    sources.append(maps.digest(Path(__file__).read_bytes()))
    recipe=maps.seal(dest/'plan.json',dict(models=[PRIMARY,SECONDARY],
        memory=MEMORY,code=sources,versions=[cv2.__version__,onnxruntime.__version__]))
    with ProcessPoolExecutor(workers) as pool:
        jobs={}
        loaded={}
        for role in roles:
            frames=data.read(folder,role)
            loaded[role]=frames
            for seq in partition(frames):
                for rows,keep in windows(seq):
                    file=dest/role/(str(rows[keep]['stamp'])+'.json')
                    jobs[pool.submit(clip,folder,rows,keep,recipe,file)]=role
        results={}
        for job in as_completed(jobs):
            items=job.result()
            for row in items:
                if row['key'] in results:
                    raise ValueError('Repeated source')
                results[row['key']]=row
            print(jobs[job],len(results),flush=True)
        for role,frames in loaded.items():
            rows=[results.pop(r['digest']) for r in frames]
            print(role,maps.seal(dest/(role+'.json'),dict(plan=recipe,rows=rows)),flush=True)
        if results:
            raise ValueError('Duplicate or extra detection')


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('roles',nargs='+',choices=data.SPLITS)
    parser.add_argument('--workers',type=int,default=5,choices=range(1,8))
    args=parser.parse_args()
    run(args.folder,args.roles,args.workers)
