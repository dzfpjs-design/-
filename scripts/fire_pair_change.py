"""Contrast with the earlier local background for supplementary prompts only."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import os

from scripts.fire_pair_eval import normalize, read, seal, sha, summarize, freeze
from scripts.fire_pair_consistency import preflight


def change(now,old,box):
    """Estimate translation/exposure on the ring, then measure the central residual."""
    import cv2
    import numpy as np
    if now.shape!=old.shape or len(now.shape)!=2 or now.dtype!=np.uint8 or old.dtype!=np.uint8:
        raise ValueError('Unregistered image geometry')
    h,w=now.shape
    l,t,r,b=normalize(box)
    x,y=int(w*(l+r)/2),int(h*(t+b)/2)
    rx=min(96,max(5,round((r-l)*w*.5)))
    ry=min(96,max(5,round((b-t)*h*.5)))
    margin=3
    i,j=max(margin,y-ry*3),min(h-margin,y+3*ry+1)
    u,v=max(margin,x-3*rx),min(w-margin,x+3*rx+1)
    ys,xs=np.ogrid[i:j,u:v]
    radial=np.maximum(abs(ys-y)/ry,abs(xs-x)/rx)
    inside=radial<=1.
    ring=radial>=1.45
    if inside.sum()<16 or ring.sum()<40:
        return None
    anchor=now[i:j,u:v]
    # Only the ring votes on alignment. Never slide smoke itself out of view.
    if anchor[ring].std()>2:
        search=old[i-margin:j+margin,u-margin:v+margin]
        scores=cv2.matchTemplate(search,anchor,cv2.TM_CCOEFF_NORMED,mask=ring.astype('uint8'))
        scores=np.where(np.isfinite(scores),scores,-1.)
        best=float(scores.max())
        if best>.45 and best>scores[margin,margin]+.015:
            dy,dx=np.unravel_index(scores.argmax(),scores.shape)
            old=search[dy:dy+j-i,dx:dx+v-u]
        else:
            old=old[i:j,u:v]
    else:
        old=old[i:j,u:v]
    delta=anchor.astype(np.float32)-old
    residual=np.abs(delta-np.median(delta[ring]))
    core=float(np.percentile(residual[inside],75))
    surround=float(np.percentile(residual[ring],75))
    return dict(signal=core,background=surround,score=core*core/(2.+surround))


def patch(root,row,box):
    import cv2
    from scripts.fire_pair_model import view
    if not box:
        return None
    def grey(k):
        return cv2.cvtColor(view(root,row[k]),cv2.COLOR_RGB2GRAY)
    return change(grey('current'),grey('reference'),box)


def fit(root,folder,work):
    # Determine a floor using only the distribution of changes in true
    # training boxes. Later data never influence this cutoff.
    import cv2
    cv2.setNumThreads(1)
    source=folder/'train.json'
    training=read(source)
    if any(r['split']!='train' for r in training):
        raise ValueError('Not training material')
    groups=[r for r in training if r['box']]
    with ThreadPoolExecutor(6) as pool:
        values=list(pool.map(lambda r:patch(root,r,r['box']),groups))
    if any(item is None for item in values):
        raise ValueError('Insufficient context to calibrate')
    floors=[]
    for start,end in [(0,60),(61,10000)]:
        vals=sorted(v['score'] for r,v in zip(groups,values,strict=True) if start<=r['t']<=end)
        if len(vals)<20:
            raise ValueError('Insufficient positive training boxes')
        floors.append(vals[int(len(vals)*.05)])
    config=dict(training=sha(source.read_bytes()),script=sha(Path(__file__).read_bytes()),
                train_boxes=len(groups),cutoff=min(floors),floors=floors)
    freeze(work/'change.json',config)
    print(config['train_boxes'],config['floors'],flush=True)


def rescore(rows,prior,values,cutoff):
    # No evidence is removed. These lists only measure which additional
    # prompts would have appeared. Always preserve original dual alerts.
    result=[]
    for r,answers,value in zip(rows,prior,values,strict=True):
        item={'dual':answers['dual']}
        for method in ('scaled','confirmed','repeated'):
            enabled=value is not None and value['score']>=cutoff and value['signal']>0
            item[method]=answers['dual'] or (answers[method] if enabled else None)
        result.append(item)
    return result


def evaluate(root,folder,work,extras):
    import cv2
    cv2.setNumThreads(1)
    config=read(work/'change.json')
    if (sha(Path(__file__).read_bytes())!=config['script']
            or sha((folder/'train.json').read_bytes())!=config['training']):
        raise ValueError('Changed calibration')
    sets,_=seal(root,folder,work,extras)
    sets['preflight']=preflight(folder,read(work/'preflight-lock.json'))
    for name,rows in sets.items():
        source=extras if name=='controls' else root
        prior=read(work/(name+'.responses.json'))
        with ThreadPoolExecutor(5) as pool:
            values=list(pool.map(lambda p:patch(source,p[0],p[1]['supplement_only']),
                                 zip(rows,prior,strict=True)))
        responses=rescore(rows,prior,values,config['cutoff'])
        metrics=summarize(rows,{k:[r[k] for r in responses] for k in responses[0]})
        freeze(work/(name+'.change.json'),dict(values=values,results=responses,metrics=metrics))
        print(name,{k:[v['located'],v['early'],v['negative_frames']] for k,v in metrics['methods'].items()})


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    for item in ('root','folder','work','extras'):
        parser.add_argument(item,type=Path)
    parser.add_argument('--fit',action='store_true')
    args=parser.parse_args()
    if args.fit:
        fit(args.root,args.folder,args.work)
    else:
        evaluate(args.root,args.folder,args.work,args.extras)
