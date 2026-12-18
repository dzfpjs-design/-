"""Extract frozen frame features without consulting a detection, a label or role-specific scores."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import json
import os
from scripts import fire_feature_maps as maps
from scripts.fire_season_archive import SAMPLING, name, collect, timestamps

SPLITS = {
    'learn': SAMPLING['learn'],
    'ridge': tuple(('rdmrc-n','20261124',q) for q in (3,4)),
    'coast': SAMPLING['calibrate'][2:],
    'near': tuple(('bm-s','20261208',q) for q in (5,6)),
    **{k:v for k,v in SAMPLING.items() if len(v)==8},
}


def read(root,role):
    entries=SPLITS[role]
    index=json.loads((root/(role+'.json')).read_bytes())
    record=json.loads(maps.checked(root/(role+'-plan.json'),index['plan']))
    if record['segments']!=[name(segment) for segment in entries] or record['role']!=role:
        raise ValueError('Changed station plan')
    combined=[]
    for row,part in zip(entries,index['segments'],strict=True):
        if name(row)!=part['segment']:
            raise ValueError('Wrong station or period')
        folder=root/name(row)
        cam,date,q=row
        doc=json.loads(maps.checked(folder/'frames.json',part['index']))
        src=json.loads(maps.checked(folder/'source.json',part['pin']))
        clock=timestamps(maps.checked(folder/(name(row)+'.txt'),src['items'][0]['sha']),q,date)
        if doc['source']!=part['pin']:
            raise ValueError('Unknown video')
        for f,t in zip(doc['frames'],clock,strict=True):
            if (f['stamp']!=t or f['group']!=date+'_'+cam+'-mobo-c' or
                f['file']!=name(row)+'/frames/'+str(t)+'.jpg'):
                raise ValueError('Exposure order or location changed')
            combined.append(f)
    if len({f['digest'] for f in combined})!=len(combined):
        raise ValueError('Verify duplicate or frozen frame before use')
    return combined


def cache(root,out,role,pool,plan):
    frames=read(root,role)
    jobs=[(root,r,out/'cache',plan) for r in frames]
    features=[]
    for i,rec in enumerate(pool.map(maps.extract,jobs),1):
        features.append(rec)
        if i%360==0:
            print(role,i,len(frames),flush=True)
    print(role,maps.seal(out/(role+'.json'),dict(recipe=plan,images=frames,rows=features)),flush=True)


def run(base,roles,workers):
    import onnxruntime,cv2,onnx,numpy
    src=base/'季节值守/固定机位'
    dest=src/'特征'
    graph,channels=maps.export()
    meta=json.loads((base/'时序特征定位/recipe.json').read_bytes())
    if (maps.digest(graph)!=meta['graph'] or meta['channels']!=channels or
        meta['versions']!=[cv2.__version__,numpy.__version__,onnx.__version__,onnxruntime.__version__]
        or maps.digest(Path(maps.__file__).read_bytes())!=meta['source'][0]):
        raise ValueError('Incompatible feature extractor')
    plan=maps.seal(dest/'recipe.json',meta)
    with ProcessPoolExecutor(workers,initializer=maps.init,initargs=(graph,channels)) as pool:
        for role in roles:
            cache(src,dest,role,pool,plan)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('roles',nargs='+',choices=SPLITS)
    parser.add_argument('--workers',type=int,default=5,choices=range(1,9))
    parser.add_argument('--fetch',action='store_true')
    args=parser.parse_args()
    if args.fetch:
        for s in args.roles:
            collect(args.root/'季节值守/固定机位',s,SPLITS[s],True)
    run(args.root,args.roles,args.workers)
