"""Learn smoke edges on six-frame training views. Keep the original peak and cutoff."""
import argparse
import math
import os
from pathlib import Path

import cv2
import numpy as np
import torch
from scripts import fire_bounds_model as edge,fire_motion_train as fit
from scripts import fire_motion_frames as clips,fire_motion_replay as replay
from scripts.fire_onset import require,read
from scripts.fire_onset_rank import iou

NORM=np.array([clips.W,clips.H]*2,np.float32)
SEED=17601
EPOCHS=24
STEPS=30
SCALES=(128,224)
CHECKS=(6,12,18,24)


def crop(image,center,side):
    x,y=np.clip(np.rint(center-side/2),0,NORM[:2]-side).astype(int)
    patch=cv2.resize(image[y:y+side,x:x+side],(112,112),interpolation=cv2.INTER_LINEAR)
    return patch,np.array([x,y,x,y],dtype='f')


def eligible(root,part):
    require(part in ('train','valid'),'Training and calibration only')
    path=root/clips.HOME/part
    tags=clips.maps.manifest(root,part,True)
    known=fit.prior.eligible(tags)
    by_key={r['digest']:r for r in tags}
    rows,entries=clips.read(root,part)
    use=[]
    for r,e in zip(rows,entries,strict=True):
        tag=by_key[r['digest']]
        if e['state']=='ok' and e['key'] in known and tag['target']:
            use.append((tag,clips.load(path,e)))
    return use


def example(row,rng):
    item,image=row
    bounds=item['box']
    side=int(rng.choice([112,128,176,224,272]))
    target=np.zeros(4,dtype='f')
    if bounds:
        box=np.asarray(bounds,dtype='f')*NORM
        center=(box[:2]+box[2:])/2
        center+=rng.uniform(-.135,.135,2)*side
    else:
        center=rng.random(2)*NORM[:2]
    patch,origin=crop(image,center,side)
    if bounds:
        target[:]=np.clip((box-origin)/side,0,1)
    if rng.random()<.5:
        patch=patch[:,::-1].copy()
        if bounds:
            target[[0,2]]=1-target[[2,0]]
    gain=float(rng.uniform(.7,1.3))
    return cv2.addWeighted(patch,gain,patch,0.,128.*(1-gain)),target


def batches(data):
    pos=[row for row in data if row[0]['box'] and row[0]['t']<=60]
    later=[row for row in data if row[0]['box'] and row[0]['t']>60]
    pre=[row for row in data if not row[0]['box']]
    require(min(len(pos),len(later),len(pre))>0,'Incomplete training')
    print('train',len(pos),len(later),len(pre),flush=True)
    def batch(seed):
        rng=np.random.default_rng(seed)
        examples=[example(pool[i],rng) for pool,n in ((pos,20),(later,16),(pre,12))
                  for i in rng.integers(0,len(pool),size=n)]
        return tuple(np.stack(k) for k in zip(*examples))
    return batch


def project(proposal,rects):
    # Do not let refinement jump to another point or invent an extra location.
    x,y=(proposal[:2]+proposal[2:])/2
    rect=np.mean(rects,axis=0)
    if not np.isfinite(rect).all():
        raise ValueError('Non-finite edge')
    l,t,r,b=np.clip(rect/NORM,0,1)
    if l<=x<=r and t<=y<=b and l<r and t<b:
        return [float(l),float(t),float(r),float(b)]
    return proposal.tolist()


@torch.inference_mode()
def refine(model,images,proposals,device):
    model.eval()
    result=[]
    for j in range(0,len(images),16):
        batch=images[j:j+16]
        boxes=np.asarray(proposals[j:j+16],dtype='f')
        samples=[]
        for image,b in zip(batch,boxes,strict=True):
            center=(b[:2]+b[2:])*.5*NORM[:2]
            for side in SCALES:
                samples.append(crop(image,center,side))
        x,origin=map(np.stack,zip(*samples))
        _,logits,_=model(fit.net.tensor(x,device).contiguous())
        corners=edge.decode(logits).cpu().numpy()
        boxes2=(corners*np.tile(SCALES,len(batch))[:,None]+origin).reshape(len(batch),len(SCALES),4)
        result.extend(project(b,ref) for b,ref in zip(boxes,boxes2,strict=True))
    return result


def validation(root):
    # Read exactly the already frozen peaks. No choice by closeness to a label.
    store=root/clips.HOME/'fit'
    setup=read(store/'selected.json',replay.SELECTED)
    scores=read(store/(str(setup['epoch'])+'-calibration.json'),setup['scores'])
    targets=eligible(root,'valid')
    lookup={r[0]['digest']:r for r in targets if r[0]['box']}
    keys=fit.prior.eligible(clips.maps.manifest(root,'valid',True))
    selection=[r for r in clips.read(root,'valid')[1] if r['state']=='ok' and r['key'] in keys]
    require(len(scores)==len(selection)+setup['calibration']['ridge'],'Missing calibration signals')
    associated=[(lookup[r['key']],s) for r,s in zip(selection,scores[:len(selection)],strict=True)
                if r['key'] in lookup and s['score']>setup['calibration']['cutoff']]
    require(associated,'No tunable proposals')
    return [r[0][1] for r in associated],[r[1]['box'] for r in associated],[r[0][0] for r in associated]


def measure(tags,estimates):
    overlaps=[iou(r['box'],box) for r,box in zip(tags,estimates,strict=True)]
    return [sum(o>=.5 and t['t']<=60 for o,t in zip(overlaps,tags)),
            sum(o>=.5 for o in overlaps),round(sum(overlaps),6)]


def protocol(root,device):
    return dict(code=[clips.source.file_sha(Path(x)) for x in (__file__,edge.__file__)],
                steps=STEPS,epochs=EPOCHS,device=device,selected=replay.SELECTED,scales=list(SCALES),
                training=clips.source.file_sha(root/clips.HOME/'train/index.json'),
                calibration=clips.source.file_sha(root/clips.HOME/'valid/index.json'))


def train(root,device):
    torch.set_num_threads(2)
    torch.manual_seed(SEED)
    clips.init()
    path=root/clips.HOME/'edges'
    fit.load(root,device)
    signature=clips.maps.seal(path/'plan.json',protocol(root,device))
    data=batches(eligible(root,'train'))
    images,boxes,tags=validation(root)
    original=measure(tags,boxes)
    print('eligible calibration',len(tags),original,flush=True)
    model=edge.Bounds().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=.002)
    history=[]
    start=0
    for epoch in CHECKS:
        mark=path/(str(epoch)+'.json')
        if not mark.exists():
            break
        record=read(mark)
        require(record['plan']==signature and record['epoch']==epoch,'Invalid progress')
        state=fit.restore(path/(str(epoch)+'.pt'),record['checkpoint'])
        require(state['epoch']==epoch and state['plan']==signature,'Wrong weights')
        model.load_state_dict(state['weights'])
        opt.load_state_dict(state['optimizer'])
        require(record['quality']==measure(tags,state['predictions']),'Unverified ranking')
        history.append(record)
        start=epoch
    with fit.ThreadPoolExecutor(4) as pool:
        for epoch in range(start+1,EPOCHS+1):
            model.train()
            torch.manual_seed(SEED+epoch)
            for group in opt.param_groups:
                group['lr']=.002*(.12+.88*math.cos(epoch*math.pi/(2*EPOCHS))**2)
            total=0
            for x,y in pool.map(data,range(SEED+epoch*STEPS,SEED+(epoch+1)*STEPS)):
                opt.zero_grad(set_to_none=True)
                loss=edge.losses(model(fit.net.tensor(x,device).contiguous()),torch.from_numpy(y).to(device))
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(),8.)
                opt.step()
                total+=loss.detach()
            value=total.cpu().item()/STEPS
            require(math.isfinite(value),'Divergent')
            if epoch in CHECKS:
                refined=refine(model,images,boxes,device)
                file=path/(str(epoch)+'.pt')
                if file.exists():
                    os.replace(file,path/(clips.source.file_sha(file)+'.orphan'))
                pin=fit.store(file,dict(epoch=epoch,plan=signature,weights=model.state_dict(),
                    optimizer=opt.state_dict(),predictions=refined))
                record=dict(plan=signature,epoch=epoch,checkpoint=pin,quality=measure(tags,refined))
                clips.maps.seal(path/(str(epoch)+'.json'),record)
                print(epoch,round(value,3),record['quality'],flush=True)
                history.append(record)
    best=max(history,key=lambda r:r['quality'])
    selected=dict(chosen=best,original=original,improved=best['quality']>original)
    print('selected',best['epoch'],clips.maps.seal(path/'selected.json',selected),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--device',default='mps',choices=['mps','cpu'])
    args=parser.parse_args()
    train(args.root.resolve(),args.device)
