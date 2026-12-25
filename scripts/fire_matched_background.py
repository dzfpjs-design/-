"""Train-only, equal-lag examples from a camera's own earlier recordings."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import argparse
import os

from scripts import fire_plume_pairs as pairs, fire_plume_vectors as vectors
from scripts import fire_semantic_local as local
from scripts.fire_semantic_inputs import digest, load, require, store

PLAN = '36ac46adb0de31d3ea92c69c026dbda21d84c79ff0e1cb3b795f6d640f3f5bf5'
MODELS = 'e4ec5caee0f0dda0cb454d3cd72574c382497934f6937d45d800e17012bf399a'
OLD = 'd93d7850ccfec0272a11c88d7fa5417b956819ab4432635efb31a07f0f378f12'
RULE = dict(gaps=[60,120],background=[-1800,-600],train_only=True,
            matched_scene=True,live=False,release=False,acceptance=False)


def intervals(rows,t,gap):
    """A positive endpoint and a background endpoint, both measured over the same lag."""
    require(gap in RULE['gaps'],'Unsupported training lag')
    if t-gap not in rows:
        return
    now,prior = rows[t],rows[t-gap]
    require(now['box'] and now['target'] and 0<=t<=180,'Missing positive')
    if prior['t']>=0 and not prior['box']:
        return
    for end in sorted(rows,reverse=True):
        if end>RULE['background'][1] or end-gap<RULE['background'][0] or end-gap not in rows:
            continue
        pack = now,prior,rows[end],rows[end-gap]
        require(len({r['group'] for r in pack})==1 and all(r['split']=='train' for r in pack)
                and all(r['t']==k for r,k in zip(pack,(t,t-gap,end,end-gap),strict=True))
                and len({r['stamp']-r['t'] for r in pack})==1
                and all(not r['box'] for r in pack if r['t']<0),'Inconsistent training sequence')
        if len({v['digest'] for v in pack})==4:
            yield pack


def sources(root,plan):
    from scripts import fire_pair_data as archive
    truth = load(root/'样本库/labels/all_boxes.json',archive.LABELS['all_boxes.json'])
    raw = load(root/'烟羽专用训练/history/train.json',pairs.SOURCE)
    selected = {v['group']:{} for v in plan['triples']}
    for r in raw:
        if r['group'] not in selected:
            continue
        name,t = r['group'],r['t']
        photos = selected[name]
        require(t not in photos and r['split']=='train' and r['site']==pairs.station(name)
                and r['event']==name[:8] and all(abs(archive.date(name)-d)>3 for d in plan['days']),
                'Training exposure crossed a holdout')
        path = Path(r['file'])
        require(path.parent==Path('frames')/name and path.stem.split('_')[0]==str(r['stamp'])
                and bool(truth.get(name+'/'+path.stem))==bool(r['box']),'Contradictory training label')
        photos[t] = r
    return selected


def select(paths):
    import cv2
    from generic_agents.smoke_detector import _decode
    from generic_agents.smoke_fixed_view import camera_view, same_background
    from generic_agents.smoke_sequence import SmokeFrame
    cv2.setNumThreads(1)
    root,work,previous,peaks,old,_ = paths
    plan,_,regions,prior,_,_,_ = vectors.catalog(root,work,previous,peaks,old,PLAN)
    _,_,base,cases,requests = pairs.frozen.inputs(root,work,previous)
    testing = {requests[r['id']]['sha']:requests[r['id']] for k,rows in cases.items()
               if k in plan['blocked'] for r in rows}
    for items in (regions['frames'],prior['requests']):
        testing.update({r['sha']:r for r in items.values()})
    groups = sources(root,plan)
    pool = {}
    for v in plan['triples']:
        g,t = v['group'],v['elapsed']
        rows = groups[g]
        require(pairs.picture(rows[t],rows[t]['box'])==v['frames'][0] and rows[t]['site']==v['site'],
                'Different positive sample')
        for gap in RULE['gaps']:
            for pack in intervals(rows,t,gap):
                pool.update({r['digest']:pairs.picture(r,None) for r in pack})
    require(pool and set(pool).isdisjoint(r['sha'] for r in base),'Training source overlap')
    with ThreadPoolExecutor(6) as executor:
        rejected = local.distinct(root,root,peaks/'proposals',pool.values(),testing,executor)
    print('photos',len(pool),'evaluation',len(testing),'excluded',len(rejected),flush=True)
    samples,seen = [],{}
    def view(r):
        k,g = r['digest'],r['group']
        if k not in seen:
            frame = SmokeFrame('research',g,g,k,datetime.fromtimestamp(r['stamp'],timezone.utc),0.)
            seen[k] = camera_view(frame,_decode(local.read(root,root,pool[k])))
        return seen[k]
    for i,v in enumerate(plan['triples']):
        g,t = v['group'],v['elapsed']
        for gap in RULE['gaps']:
            for pack in intervals(groups[g],t,gap):
                if any(r['digest'] in rejected for r in pack):
                    continue
                views = list(map(view,pack))
                if len({p.pixels_sha256 for p in views})!=4:
                    continue
                if not all(same_background(x,y) for j,x in enumerate(views) for y in views[j+1:]):
                    continue
                samples.append(dict(index=i,site=v['site'],gap=gap,stamps=[r['stamp'] for r in pack],
                       prior_marked=bool(pack[1]['box']),
                       frames=[pairs.picture(r,pack[0]['box']) for r in pack]))
                break
    for gap in RULE['gaps']:
        rows = [x for x in samples if x['gap']==gap]
        require(rows and all(any(x['site'] not in held for x in rows)
                             for held in plan['blocked'].values()),'No disjoint training data')
        print(gap,'samples',len(rows),'sites',len({x['site'] for x in rows}),
              'prior marked',sum(x['prior_marked'] for x in rows))
    return dict(plan=PLAN,source=pairs.SOURCE,code=digest(Path(__file__).read_bytes()),rule=RULE,
                rejected=sorted(rejected),evaluated=len(testing),samples=samples)


def jobs(plan,old):
    require(plan['plan']==PLAN and plan['rule']==RULE and plan['source']==pairs.SOURCE
            and plan['code']==digest(Path(__file__).read_bytes()),'Different sample plan')
    registry = load(old/'train-plan.json',PLAN)
    keys,images = {},{}
    for s in plan['samples']:
        i,gap = s['index'],s['gap']
        x,y,u,v = s['stamps']
        ref = registry['triples'][i]
        require(gap in RULE['gaps'] and (i,gap) not in keys and x-y==gap==u-v
                and v<u<y<x and x==ref['stamps'][0] and s['site']==ref['site']
                and s['frames'][0]==ref['frames'][0] and len(s['frames'])==4
                and len({f['sha'] for f in s['frames']})==4
                and all(f['sha'] not in plan['rejected'] and f['crop']==ref['frames'][0]['crop']
                        for f in s['frames']),'Mismatched paired frames')
        names = []
        for f in s['frames']:
            name = (f['sha'],tuple(f['crop']))
            idx,_ = images.setdefault(name,(len(images),f))
            names.append(idx)
        keys[i,gap] = names
    require(0<len(images)<=vectors.BLOCK*2,'Unexpected pair volume')
    return keys,[item for _,item in images.values()]


def encode(paths,pin,weights,device):
    import cv2,torch,numpy as np
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    root,_,_,_,old,out = paths
    _,tasks = jobs(load(out/'selection.json',pin),old)
    net = local.encoder(weights,device)
    with ThreadPoolExecutor(4) as executor:
        z = local.features(tasks,root,root,net,executor)
    vectors.validate(z,len(tasks))
    buf = BytesIO()
    np.save(buf,z,allow_pickle=False)
    block = buf.getvalue()
    path = out/'pairs.npy'
    if not path.exists():
        with (out/'pairs.partial').open('xb') as stream:
            stream.write(block)
        os.replace(out/'pairs.partial',path)
    vectors.verified(path,digest(block),tasks)
    return store(out/'features.json',dict(selection=pin,block=digest(block),
                   encoder=vectors.identity(pin),count=len(tasks),device=device))


def read(paths,pin):
    old,out = paths[-2:]
    parts = load(out/'features.json',pin)
    token = parts['selection']
    selection = load(out/'selection.json',token)
    keys,tasks = jobs(selection,old)
    require(parts['encoder']==vectors.identity(token) and parts['count']==len(tasks),'Encoder drift')
    return keys,vectors.verified(out/'pairs.npy',parts['block'],tasks)


def parser():
    p = argparse.ArgumentParser()
    for k in ('root','work','previous','peaks','old','out'):
        p.add_argument(k,type=Path)
    return p


def paths(a):
    os.umask(0o077)
    return [p.resolve() for p in (a.root,a.work,a.previous,a.peaks,a.old,a.out)]


if __name__=='__main__':
    p = parser()
    p.add_argument('--selection')
    p.add_argument('--weights',type=Path)
    p.add_argument('--device',choices=('mps','cpu'),default='mps')
    a = p.parse_args()
    folders = paths(a)
    if a.selection:
        require(a.weights is not None,'Local encoder required')
        print('features',encode(folders,a.selection,a.weights.resolve(),a.device))
    else:
        print('selection',store(folders[-1]/'selection.json',select(folders)))
