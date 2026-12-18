"""Matched photos and verified hard negatives. Each image starts without camera history."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
import os
from pathlib import Path

from scripts import fire_canopy as net
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_onset import require, read, serialize, fingerprint


SOURCES={
    '外部干扰/manifest':'1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c',
    '同源复测/inputs':'256fe2302ec965a096fcb59a7c68a05d5c66fa5acfcdb35c794792b60824cea0',
    '火情原始标注/inputs':'9dc9c78d806e9d0e961a74f321e27cfceeb75bc6923a4a8f1f6f60a110063426'}
TARGETS={
    '同源复测/labels':'caa6c4bbcbf4051453f420900f3bf44d2e4d2b65f4ed5cf2cd8298ed4d1ba4ed',
    '火情原始标注/labels':'574b17c30def3260938957af54b8878b8d19413078961399184a51f72dd2b3bc'}
FOLDER='法国单帧'


def records(root):
    source=[]
    for name,sha in SOURCES.items():
        for x in read(root/(name+'.json'),sha):
            path=(Path(name).parent/x['file'])
            key=x.get('sha256',x.get('digest'))
            require((root/path).resolve().is_relative_to(root),'Unsafe image')
            source.append(dict(file=str(path),key=key))
    require(len(source)==len({x['key'] for x in source})==1230,'Wrong sample or duplicates')
    return sorted(source,key=lambda x:x['key'])


def plan(root,source):
    return net.clips.maps.seal(root/net.HOME/FOLDER/'plan.json',dict(sources=SOURCES,labels=TARGETS,
        protocol='independent',thresholds=[.05,.5],location=.5,models=net.MODELS,original=[PRIMARY,SECONDARY],
        source=fingerprint(serialize(source)),code=[fingerprint(Path(p).read_bytes())
        for p in (__file__,net.__file__,net.images.runtime.__file__)],ort=net.ort.__version__,cv=net.cv2.__version__))


@lru_cache(maxsize=1)
def models(folder):
    from generic_agents.fire_compute import load_detector
    pair=load_detector('cpu')
    require((pair.primary.digest,pair.secondary.digest)==(PRIMARY,SECONDARY),'Different original detector')
    return pair,{name:net.load(folder,name) for name in net.MODELS}


def inference(root,item):
    raw=net.clips.maps.checked(root/item['file'],item['key'])
    pair,candidates=models(root/net.HOME/'权重')
    result=pair.analyze(raw,captured_at=datetime(2000,1,1,tzinfo=timezone.utc),
                        scope_id='archive',source_id='independent',view_id='')
    require(result['secondary_score'] is not None,'Original model unavailable')
    image=net.images.runtime._decode(raw)
    return dict(key=item['key'],primary=[result['smoke_probability'],result['box']],
                secondary=[result['secondary_score'],result['secondary_box']],base=result['follow_up_box'],
                candidates={k:net.detect(m,image) for k,m in candidates.items()})


def compute(job):
    root,pin,number,rows=job
    file=root/net.HOME/FOLDER/f'{number:04d}.json'
    if not file.exists():
        net.clips.maps.seal(file,dict(plan=pin,rows=[inference(root,x) for x in rows]))
    out=read(file)
    require(out['plan']==pin and [s['key'] for s in out['rows']]==[s['key'] for s in rows],'Invalid checkpoint')
    return fingerprint(file.read_bytes())


def run(pool,root):
    src=records(root)
    pin=plan(root,src)
    jobs=[(root,pin,i//8,src[i:i+8]) for i in range(0,len(src),8)]
    hashes=[]
    for sha in pool.map(compute,jobs):
        hashes.append(sha)
        if len(hashes)%25==0:
            print(len(hashes),len(jobs),flush=True)
    return net.clips.maps.seal(root/net.HOME/FOLDER/'index.json',dict(plan=pin,blocks=hashes))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('--workers',type=int,default=10)
    args=parser.parse_args()
    os.umask(0o077)
    with ProcessPoolExecutor(args.workers) as workers:
        print(run(workers,args.root.resolve()))
