"""Reproducible development-only temporal smoke model with recoverable training steps."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import os
from pathlib import Path
import time

import numpy as np
import torch

from scripts import fire_motion_net as net, fire_motion_frames as clips
from scripts import fire_rise_train as prior, fire_feature_rank as rank
from scripts.fire_onset import fingerprint,serialize,require,read
from scripts.fire_onset_rank import iou

SEED = 41795
EPOCHS = 40
STEPS = 50
CHECKS = (8,16,24,32,40)
PARTS = ('train','valid','ridge')


def identities(rows):
    return ({r['group'][:8] for r in rows},{r['digest'] for r in rows},
            {(r['group'].rsplit('_',1)[1],r['stamp']) for r in rows})


def plan(root,device):
    split = rank.boundaries(root)
    records = [clips.read(root,k)[0] for k in PARTS]
    for i,s in enumerate(records):
        for t in records[:i]:
            require(not any(a & b for a,b in zip(identities(s),identities(t),strict=True)),
                    'Overlapping weight and threshold data')
    return dict(split=split,seed=SEED,epochs=EPOCHS,steps=STEPS,checks=list(CHECKS),device=device,
                torch=str(torch.__version__),files=[clips.source.file_sha(Path(p)) for p in
                (__file__,net.__file__,net.head.__file__,prior.__file__,clips.__file__)],
                sets={p:clips.source.file_sha(root/clips.HOME/p/'index.json') for p in PARTS})


def data(root,part):
    require(part in PARTS,'No replay labels or exposures in development')
    rows,entries = clips.read(root,part)
    folder = root/clips.HOME/part
    if part=='ridge':
        truth={}
        include={r['digest'] for r in rows}
    else:
        tagged=clips.maps.manifest(root,part,True)
        truth={r['digest']:r for r in tagged}
        include=prior.eligible(tagged)
    def get(entry):
        label=truth.get(entry['key'],{})
        return clips.load(folder,entry),label.get('box'),label.get('t')
    with ThreadPoolExecutor(6) as io_workers:
        return list(io_workers.map(get,[e for e in entries if e['key'] in include and e['state']=='ok']))


@torch.inference_mode()
def predict(model,images,device):
    model.eval()
    outputs=[]
    for p in range(0,len(images),6):
        tile=net.tensor(np.stack(images[p:p+6]),device)
        outputs.extend(net.head.peaks(model(tile)))
    return outputs


def calibrate(validation,results):
    """Constrain extra work without labelling unreviewed camera days as no-fire."""
    negatives,unknown,marked=[],[],[]
    for (_,truth,seconds),result in zip(validation,results,strict=True):
        s=result['score']
        require(math.isfinite(s),'Non-finite prediction')
        if seconds is None:
            unknown.append(s)
        elif truth is None:
            require(seconds<0,'Unlabelled later frame cannot set threshold')
            negatives.append(s)
        else:
            marked.append((seconds,s,iou(result['box'],truth)))
    require(min(len(negatives),len(unknown),len(marked))>=2,'Missing calibration exposures')
    # Strictly above the larger of the two second highest scores.
    cutoff=max(sorted(v)[-2] for v in (negatives,unknown))
    early=sum(t<=60 and s>cutoff and overlap>=.5 for t,s,overlap in marked)
    hits=sum(s>cutoff and overlap>=.5 for _,s,overlap in marked)
    rank=[early,hits,round(sum(v for _,s,v in marked if s>cutoff),6)]
    return dict(cutoff=cutoff,early=early,hits=hits,rank=rank,labels=len(marked),
                early_labels=sum(t<=60 for t,_,_ in marked),controls=len(negatives),ridge=len(unknown),
                prior_hints=sum(s>cutoff for s in negatives),ridge_hints=sum(s>cutoff for s in unknown))


def store(path,value):
    out=io.BytesIO()
    torch.save(value,out)
    return clips.maps.store(path,out.getvalue())


def restore(path,sha):
    return torch.load(io.BytesIO(clips.maps.checked(path,sha)),map_location='cpu',weights_only=True)


def train(root,device):
    clips.init()
    torch.set_num_threads(2)
    torch.manual_seed(SEED)
    home=root/clips.HOME/'fit'
    signature=clips.maps.seal(home/'plan.json',plan(root,device))
    if (home/'selected.json').exists():
        load(root,device)
        return
    training=net.Draw(data(root,'train'))
    calibration=data(root,'valid')+data(root,'ridge')
    print('eligible',len(training.early),len(training.later),len(training.controls),len(calibration),flush=True)
    model=net.Motion().to(device)
    opt=torch.optim.AdamW(model.parameters(),lr=.0018,weight_decay=.002)
    first=0
    history=[]
    for epoch in range(1,EPOCHS+1):
        path=home/(str(epoch)+'.json')
        if not path.exists():
            break
        record=read(path)
        require(record['plan']==signature and record['epoch']==epoch,'Stale training state')
        history.append(record)
        first=epoch
    if first:
        record=history[-1]
        checkpoint=restore(home/(str(first)+'.pt'),record['checkpoint'])
        require(checkpoint['plan']==signature and checkpoint['epoch']==first,'Wrong step')
        model.load_state_dict(checkpoint['weights'])
        opt.load_state_dict(checkpoint['optimizer'])
        print('resumed',first,flush=True)
    with ThreadPoolExecutor(5) as pool:
        for epoch in range(first+1,EPOCHS+1):
            start=time.monotonic()
            model.train()
            for group in opt.param_groups:
                group['lr']=.002*min(1.,epoch/3)*(.05+.95*math.cos((epoch-1)*math.pi/(2*EPOCHS))**2)
            total=0
            for x,y in pool.map(training.batch,range(SEED+epoch*STEPS,SEED+(epoch+1)*STEPS)):
                opt.zero_grad(set_to_none=True)
                pred=model(net.tensor(x,device))
                loss=net.loss(pred,torch.from_numpy(y).to(device))
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(),8.)
                opt.step()
                total+=loss.detach()
            loss=float(total.cpu().item())/STEPS
            require(math.isfinite(loss),'Diverging run')
            record=dict(epoch=epoch,loss=loss,plan=signature)
            if epoch in CHECKS:
                out=predict(model,[x[0] for x in calibration],device)
                record['calibration']=calibrate(calibration,out)
                record['scores']=clips.maps.seal(home/(str(epoch)+'-calibration.json'),out)
            # Replace only an orphan created by a crash between the model and its commit record.
            file=home/(str(epoch)+'.pt')
            if file.exists() and not (home/(str(epoch)+'.json')).exists():
                os.replace(file,file.with_name(str(epoch)+'-'+clips.source.file_sha(file)+'.orphan'))
            record['checkpoint']=store(file,dict(plan=signature,epoch=epoch,weights=model.state_dict(),
                                                  optimizer=opt.state_dict()))
            clips.maps.seal(home/(str(epoch)+'.json'),record)
            history.append(record)
            print('epoch',epoch,'loss',round(loss,3),'s',round(time.monotonic()-start,2),
                  record.get('calibration',''),flush=True)
    chosen=max([r for r in history if 'calibration' in r],key=lambda r:r['calibration']['rank'])
    print('selected',chosen['epoch'],clips.maps.seal(home/'selected.json',chosen),flush=True)


def load(root,device):
    path=root/clips.HOME/'fit'
    result=read(path/'selected.json')
    protocol=read(path/'plan.json',result['plan'])
    require(protocol==plan(root,protocol['device']),'Development inputs changed')
    eligible=[read(path/(str(e)+'.json')) for e in CHECKS]
    require(all(row['plan']==result['plan'] and row['epoch']==n for row,n in zip(eligible,CHECKS,strict=True))
            and result==max(eligible,key=lambda x:x['calibration']['rank']),'Wrong checkpoint')
    e=result['epoch']
    record=restore(path/(str(e)+'.pt'),result['checkpoint'])
    require(record['epoch']==e and record['plan']==result['plan'],'Changed checkpoint')
    model=net.Motion()
    model.load_state_dict(record['weights'])
    return model.eval().to(device),result['calibration']['cutoff']


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('--device',choices=['cpu','mps'],default='cpu')
    args=cli.parse_args()
    train(args.root.resolve(),args.device)
