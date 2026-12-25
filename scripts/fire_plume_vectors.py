"""Reusable local image features. No external inference, training or publication."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import os

from scripts import fire_plume_pairs as pairs, fire_semantic_local as local
from scripts.fire_semantic_inputs import load,store,require,digest

BLOCK = 128


def catalog(root,work,previous,peaks,out,token):
    plan = load(out/'train-plan.json',token)
    require(plan['code']==digest(Path(pairs.__file__).read_bytes()) and plan['rule']==pairs.RULE
            and plan['source']==pairs.SOURCE and plan['seed']==pairs.frozen.capture.TRANSFER
            and plan['regions']==pairs.CURRENT and plan['history']==pairs.EARLIER,'Different selection')
    _,head,base,_,_ = pairs.frozen.inputs(root,work,previous)
    regions = load(peaks/'areas.json',pairs.CURRENT)
    prior = load(peaks/'prior.json',pairs.EARLIER)
    jobs = {f'seed/{i:03d}':v for i,v in enumerate(base)}
    jobs.update({f'train/{i:03d}/{j}':v for i,t in enumerate(plan['triples'])
                 for j,v in enumerate(t['frames'])})
    jobs.update({'now/'+k:v for k,v in regions['frames'].items()})
    jobs.update({'past/'+k:v for k,v in prior['requests'].items()})
    training = {v['sha']:v for k,v in jobs.items() if k.startswith(('seed/','train/'))}
    testing = {v['sha']:v for k,v in jobs.items() if k.startswith(('now/','past/'))}
    require(training.keys().isdisjoint(testing) and len(jobs)==len(base)+3*len(plan['triples'])+
            len(regions['frames'])+len(prior['requests']),'Overlap or missing locations')
    return plan,head,regions,prior,jobs,training,testing


def identity(token):
    return dict(plan=token,encoder=local.probe.FILES,crops=local.RULE,
                code=[digest(Path(f).read_bytes()) for f in (__file__,local.__file__)],block=BLOCK)


def chunks(jobs):
    keys = sorted(jobs)
    for i in range(0,len(keys),BLOCK):
        yield f'{i:05d}.npy',keys[i:i+BLOCK]


def validate(x,n):
    import numpy as np
    require(x.shape==(n,1536) and x.dtype==np.float64 and np.isfinite(x).all()
            and np.allclose(np.linalg.norm(x,axis=1),1.,atol=1.e-5),'Invalid features')


def verified(path,token,keys):
    import numpy as np
    require(path.is_file() and not path.is_symlink() and path.stat().st_size<=2_000_000,
            'Unexpected feature block')
    raw = path.read_bytes()
    require(digest(raw)==token,'Feature checksum mismatch')
    x = np.load(BytesIO(raw),allow_pickle=False)
    validate(x,len(keys))
    return x


def encode(paths,token,weights,device):
    import torch,transformers,cv2,PIL
    import numpy as np
    torch.set_num_threads(6)
    cv2.setNumThreads(1)
    root,_,_,peaks,out = paths
    *_,jobs,training,testing = catalog(*paths,token)
    folder = out/'vectors'
    folder.mkdir(exist_ok=True,mode=0o700)
    source = store(folder/'plan.json',dict(identity=identity(token),device=device,
               versions=[torch.__version__,transformers.__version__,np.__version__,cv2.__version__,PIL.__version__]))
    print('regions',len(jobs),'photos',len(training),len(testing),flush=True)
    with ThreadPoolExecutor(6) as pool:
        rejected = local.distinct(root,root,peaks/'proposals',training.values(),testing,pool)
        print('near matches',len(rejected),flush=True)
        require(not rejected,'Possible training duplicate')
        net = local.encoder(weights,device)
        parts = {}
        for name,keys in chunks(jobs):
            path = folder/name
            seal = path.with_suffix('.sha256')
            if seal.exists():
                pin = seal.read_text().strip()
            else:
                x = local.features([jobs[k] for k in keys],root,peaks/'proposals',net,pool)
                validate(x,len(keys))
                data = BytesIO()
                np.save(data,x,allow_pickle=False)
                pin = digest(data.getvalue())
                if path.exists():
                    verified(path,pin,keys)
                else:
                    partial = path.with_suffix('.wip')
                    partial.write_bytes(data.getvalue())
                    os.replace(partial,path)
                pending = seal.with_suffix('.pending')
                pending.write_text(pin)
                os.replace(pending,seal)
            verified(path,pin,keys)
            parts[name] = pin
            print(name,len(keys),flush=True)
    print('features',store(folder/'index.json',dict(source=source,parts=parts)))


def read(paths,pin):
    folder = paths[-1]/'vectors'
    index = load(folder/'index.json',pin)
    source = load(folder/'plan.json',index['source'])
    token = source['identity']['plan']
    require(source['identity']==identity(token),'Different feature protocol')
    plan,head,regions,prior,jobs,_,_ = catalog(*paths,token)
    values = {}
    require(index['parts'].keys()=={n for n,_ in chunks(jobs)},'Different batch list')
    for name,keys in chunks(jobs):
        x = verified(folder/name,index['parts'][name],keys)
        values.update(zip(keys,x,strict=True))
    return plan,head,regions,prior,values


def parser():
    p = argparse.ArgumentParser()
    for name in ('root','work','previous','peaks','out'):
        p.add_argument(name,type=Path)
    return p


def inputs(a):
    os.umask(0o077)
    return [p.resolve() for p in (a.root,a.work,a.previous,a.peaks,a.out)]


if __name__=='__main__':
    p = parser()
    p.add_argument('--selection',required=True)
    p.add_argument('--weights',required=True,type=Path)
    p.add_argument('--device',choices=['mps','cpu'],default='mps')
    a = p.parse_args()
    encode(inputs(a),a.selection,a.weights.resolve(),a.device)
