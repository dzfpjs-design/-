"""Train and calibrate solely on the development and separate validation cameras."""
import argparse
from pathlib import Path
import numpy as np
import torch

from scripts import fire_focus_model as net, fire_focus_crops as crops
from scripts.fire_focus_scan import key, pin, source, archive, data, images_only
from scripts.fire_onset import read, require, lock
from scripts.fire_onset_rank import iou
from scripts.fire_plume_train import ensure_split

SEED = 53741
EPOCHS = 28
STEPS = 44


def patches(root,dest,part):
    _,raw=source(root,part)
    rows=images_only(raw)
    seqs=data.partition(rows)
    path=dest/part/"crops"
    files=read(path/"index.json")
    index={i["key"]:i for i in files}
    require(len(index)==len(files),"Repeated frame")
    plan=read(path/"plan.json")
    scan=dest/part/"scan"
    by_group=read(scan/"index.json")
    require(plan["code"]==data.file_sha(Path(crops.__file__)) and
            plan["source"]==pin(rows) and plan["scan"]==pin(by_group),"Input changed")
    for seq in seqs:
        prediction=archive(scan,seq)
        require(pin(prediction)==by_group[key(seq)],"Stale predictions")
        for record in prediction:
            if not record["peaks"]:
                yield record,None
                continue
            item=index.pop(record["key"])
            f=(path/item["file"]).resolve()
            require(f.is_relative_to(path.resolve()) and item["record"]==pin(record)
                    and data.file_sha(f)==item["sha"],"Damaged image patch")
            pixels=np.load(f,allow_pickle=False)
            require(pixels.dtype==np.uint8 and pixels.shape==(
                len(record["peaks"]),crops.S,crops.S,crops.C),"Invalid patch shape")
            yield record,pixels
    require(not index,"Extra patches")


def collect(root,dest,part):
    require(part in ("train","valid"),"Evaluation data cannot select parameters")
    _,raw=source(root,part)
    truth={i["digest"]:i for i in raw}
    images=[]
    labels=[]
    groups=[[],[],[],[]]
    refs=[]
    for r,batch in patches(root,dest,part):
        row=truth[r["key"]]
        if batch is None or (row["t"]>=0 and not row["box"]):
            continue
        require((row["t"]<0)==(not row["box"]),"Inconsistent annotation")
        for n,(peak,patch) in enumerate(zip(r["peaks"],batch,strict=True)):
            label=net.proposal_label(peak,row["box"])
            if label is None and part=="train":
                continue
            label=label or [0.]*4
            cat=(int(row["t"]>60) if label[2]>label[0] else 2+int(n!=0))
            groups[cat].append(len(images))
            images.append(patch)
            labels.append(label)
            refs.append((row,peak))
    return np.stack(images),np.float32(labels),groups,refs


def calibration(records,estimates):
    best={}
    for (row,peak),p in zip(records,estimates,strict=True):
        k=row["digest"]
        candidate=net.merge(peak,p)
        if candidate and (k not in best or best[k][1]["score"]<candidate["score"]):
            best[k]=(row,candidate)
    before=[c["score"] for r,c in best.values() if r["t"]<0]
    require(before,"No pre-onset validation images")
    limit=max(before)
    positives=[(r,c) for r,c in best.values() if r["box"]]
    require(positives,"No validation positives")
    admitted=[(r,iou(c["box"],r["box"])) for r,c in positives if c["score"]>limit]
    good=[r for r,v in admitted if v>=.5]
    quality=sum(v*(1+int(r["t"]<=60)) for r,v in admitted)
    return dict(limit=limit,prior=len(before),positives=len(positives),alerts=len(admitted),
                hits=len(good),early=sum(r["t"]<=60 for r in good),
                utility=quality+.5*len(good))


def train(root,dest,device):
    out=dest/"refiner"
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    ensure_split(source(root,"train")[1],source(root,"valid")[1])
    spec=dict(code=data.file_sha(Path(__file__)),model=data.file_sha(Path(net.__file__)),
              torch=str(torch.__version__),device=device,seed=SEED,
              folds={part:data.file_sha(dest/part/"crops/index.json") for part in ("train","valid")})
    lock(out/"recipe.json",spec)
    run=pin(spec)
    if (out/"best.json").exists():
        require(read(out/"best.json")["run"]==run,"Existing weights not compatible")
        return
    x,y,parts,_=collect(root,dest,"train")
    valid,_,_,records=collect(root,dest,"valid")
    print("training",list(map(len,parts)),len(valid),flush=True)
    rng=np.random.default_rng(SEED)
    torch.manual_seed(SEED)
    model=net.Focus().to(device)
    optim=torch.optim.AdamW(model.parameters(),lr=.002,weight_decay=.035)
    scheduler=torch.optim.lr_scheduler.OneCycleLR(optim,max_lr=.003,
                                 epochs=EPOCHS,steps_per_epoch=STEPS,pct_start=.14)
    best=None
    journal=out/"last.pt"
    start=0
    if journal.exists():
        old=torch.load(journal,map_location="cpu",weights_only=True)
        require(old["run"]==run,"Not this training run")
        model.load_state_dict(old["model"])
        optim.load_state_dict(old["optim"])
        scheduler.load_state_dict(old["schedule"])
        rng.bit_generator.state=old["rng"]
        torch.set_rng_state(old["cpu"])
        if device=="mps":
            torch.mps.set_rng_state(old["mps"])
        best,start=old["best"],old["epoch"]
    for epoch in range(start+1,EPOCHS+1):
        model.train()
        losses=[]
        for _ in range(STEPS):
            ids=np.concatenate([rng.choice(g,n) for g,n in zip(parts,(18,18,26,34))])
            inputs,targets=net.augment(net.tensor(x[ids],device),torch.from_numpy(y[ids]).to(device),rng)
            loss=net.objective(model(inputs),targets)
            optim.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),4.)
            optim.step()
            scheduler.step()
            losses.append(loss.detach())
        metrics=calibration(records,net.infer(model,valid,device))
        if best is None or metrics["utility"]>best["metrics"]["utility"]:
            f=out/("weights-"+str(epoch)+".pt")
            torch.save(model.state_dict(),f)
            best=dict(epoch=epoch,metrics=metrics,weights=f.name,sha=data.file_sha(f),run=run)
        mean=float(torch.stack(losses).mean().cpu())
        torch.save(dict(model=model.state_dict(),optim=optim.state_dict(),schedule=scheduler.state_dict(),
                        rng=rng.bit_generator.state,cpu=torch.get_rng_state(),best=best,epoch=epoch,
                        mps=torch.mps.get_rng_state() if device=="mps" else None,run=run),
                   out/"last.partial")
        (out/"last.partial").replace(journal)
        print(epoch,round(mean,3),metrics["early"],metrics["hits"],best["epoch"],flush=True)
    lock(out/"best.json",best)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("dest",type=Path)
    cli.add_argument("--device",choices=["cpu","mps"],default="cpu")
    args=cli.parse_args()
    train(args.root,args.dest,args.device)
