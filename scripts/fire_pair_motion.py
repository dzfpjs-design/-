"""Second, retrospective ablation. Hide static RGB from the detector completely."""
import argparse
from pathlib import Path
import os

import cv2
import numpy as np
import torch

from scripts.fire_pair_data import freeze, save
from scripts.fire_pair_model import PlumeNet, crop_pair, loss, prepare, view
from scripts.fire_pair_train import choose, digest, load_samples, predict, BATCH, SEED, EPOCHS
from scripts.fire_pair_eval import seal, read, compare, overlap, summarize


class MotionNet(PlumeNet):
    def forward(self,x):
        signed=x[:,3:]
        return super().forward(torch.cat([signed,signed.abs()],dim=1))


def learn(root, folder, work, device):
    work.mkdir(mode=0o700,exist_ok=True,parents=True)
    source=Path(__file__)
    names=('fire_pair_model.py','fire_pair_train.py',source.name)
    pin=dict(training=digest(folder/'train.json'),validation=digest(folder/'valid.json'),
             files={n:digest(source.with_name(n)) for n in names},device=device,seed=SEED,
             epochs=EPOCHS,batch=BATCH,library=str(torch.__version__))
    freeze(work/'inputs.json',pin)
    train,valid=[read(folder/(n+'.json')) for n in ('train','valid')]
    if any(row['split']!=name for name,rows in [('train',train),('valid',valid)] for row in rows):
        raise ValueError('Unexpected training split')
    if any({r[k] for r in train}&{r[k] for r in valid} for k in ('site','event')):
        raise ValueError('Shared camera or event')
    torch.manual_seed(SEED)
    net=MotionNet().to(device)
    opt=torch.optim.AdamW(net.parameters(),lr=.0015,weight_decay=.001)
    checkpoint=work/'last.pt'
    start=0
    history=[]
    if checkpoint.exists():
        data=torch.load(checkpoint,map_location='cpu',weights_only=True)
        if data['pin']!=pin:
            raise ValueError('Wrong training state')
        net.load_state_dict(data['model'])
        opt.load_state_dict(data['opt'])
        history=data['history']
        start=history[-1]['epoch']
    if start<EPOCHS:
        a,b=load_samples(root,train),load_samples(root,valid)
    for epoch in range(start+1,EPOCHS+1):
        rng=np.random.default_rng(SEED+epoch)
        rate=.0015*min(1.,epoch/3.)*(.06+.94*np.cos(np.pi*(epoch-1)/(2*EPOCHS))**2)
        opt.param_groups[0]['lr']=float(rate)
        net.train()
        indices=rng.permutation(len(a))
        values=[]
        for i in range(0,len(indices),BATCH):
            chosen=indices[i:i+BATCH]
            if len(chosen)<2:
                continue
            pairs=[crop_pair(a[j],train[j]['box'],rng) for j in chosen]
            x,y=map(np.stack,zip(*pairs))
            x=prepare(torch.from_numpy(x).to(device)).contiguous()
            opt.zero_grad(set_to_none=True)
            error=loss(net(x),torch.from_numpy(y).to(device))
            error.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(),10.)
            opt.step()
            values.append(error.detach())
        value=float(torch.stack(values).mean())
        if not np.isfinite(value):
            raise ValueError('Non-finite loss')
        entry=dict(epoch=epoch,loss=value)
        if epoch%4==0:
            results=list(predict(net,b,device))
            utility,cutoff=choose(valid,results)
            path=work/f'motion-{epoch}.pt'
            torch.save({k:v.cpu() for k,v in net.state_dict().items()},work/'motion.part')
            (work/'motion.part').replace(path)
            entry.update(utility=utility,cutoff=cutoff,sha256=digest(path))
        history.append(entry)
        torch.save(dict(pin=pin,history=history,model=net.state_dict(),opt=opt.state_dict()),work/'last.part')
        (work/'last.part').replace(checkpoint)
        save(work/'history.json',history)
        print(epoch,round(value,3),round(entry.get('utility',0),3),flush=True)
    best=max((e for e in history if 'utility' in e),key=lambda e:e['utility'])
    freeze(work/'selected.json',best)
    return best


def consensus(rows,reference,rgb,delta,rgb_cut,delta_cut):
    # The primary system always keeps its own alerts. Agreement only
    # concerns the incremental prompt and cannot clear a report.
    methods={name:[] for name in ('dual','motion','dual_motion','joint')}
    for row,a,b,c in zip(rows,reference,rgb,delta,strict=True):
        if not row['current']['digest']==a['key']==b['key']==c['key']:
            raise ValueError('Pair mismatch')
        motion=c['box'] if c['score']>=delta_cut else None
        proposal=None
        if motion and b['score']>=rgb_cut and overlap(motion,b['box'])>=.3:
            proposal=[(x+y)*.5 for x,y in zip(motion,b['box'],strict=True)]
        methods['dual'].append(a['dual'])
        methods['motion'].append(motion)
        methods['dual_motion'].append(a['dual'] or motion)
        methods['joint'].append(a['dual'] or proposal)
    return methods


def run(root,folder,work,extras,device):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    target=work/'motion'
    best=learn(root,folder,target,device)
    sets,choice=seal(root,folder,work,extras)
    sets['preflight']=read(work/'preflight-lock.json')
    freeze(target/'baseline.json',dict(proof=digest(work/'evaluation.json'),
                                       preflight=digest(work/'preflight-lock.json')))
    model=MotionNet()
    weights=target/f"motion-{best['epoch']}.pt"
    if digest(weights)!=best['sha256']:
        raise ValueError('Changed model')
    model.load_state_dict(torch.load(weights,map_location='cpu',weights_only=True))
    model.to(device)
    for name,rows in sets.items():
        if name=='controls':
            frames=[np.concatenate([view(extras,r[k]) for k in ('current','reference')],axis=2) for r in rows]
        else:
            frames=load_samples(root,rows)
        proposals=[dict(**p,key=r['current']['digest']) for r,p in
                   zip(rows,predict(model,frames,device),strict=True)]
        del frames
        reference=read(work/(name+'.reference.json'))
        rgb=read(work/(name+'.estimated.json'))
        methods=consensus(rows,reference,rgb,proposals,choice['cutoff'],best['cutoff'])
        metrics=summarize(rows,methods)
        freeze(target/(name+'.json'),dict(proposals=proposals,outputs=methods,metrics=metrics))
        print(name,{k:[v['located'],v['early'],v['negative_frames']] for k,v in metrics['methods'].items()})


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('root','folder','work','extras'):
        p.add_argument(name,type=Path)
    p.add_argument('--device',default='cpu',choices=('cpu','mps','cuda'))
    run(**vars(p.parse_args()))
