"""Seal new camera predictions before evaluation. Unknown days are exposure only."""
import argparse
from pathlib import Path

import numpy as np
import torch

from scripts import fire_focus_model as net, fire_focus_train as training
from scripts.fire_focus_scan import pin, data, source, WATCH, CLEAR, EXTRA
from scripts.fire_onset import read, lock, require
from scripts.fire_plume_policy import LABELS
from scripts.fire_plume_results import old, join, assess, archive_forecast

TRUTH = "207705066e39e6c302e1f621b0c394a27c2b8860cc45a7c1da9c9f2ebba7060d"
PARTS = ("timeline","fresh","extra","watch","clear")


def replay(root,dest,part,device):
    folder=dest/"refiner"
    spec=read(folder/"recipe.json")
    best=read(folder/"best.json")
    f=folder/best["weights"]
    require(f.resolve().is_relative_to(folder.resolve()) and best["sha"]==data.file_sha(f)
            and best["run"]==pin(spec) and spec["model"]==data.file_sha(Path(net.__file__))
            and spec["code"]==data.file_sha(Path(training.__file__)), "Stale local model")
    for sub in ("train","valid"):
        require(spec["folds"][sub]==data.file_sha(dest/sub/"crops/index.json"),"Wrong training fold")
    known={x["digest"] for name in ("train","valid") for x in source(root,name)[1]}
    originals=source(root,part)[1]
    require(all(x["digest"] not in known for x in originals),"Training image repeated")
    out=dest/part/"locations.json"
    policy=dict(model=pin(best),limit=best["metrics"]["limit"],code=data.file_sha(Path(__file__)),
                device=device,crops=data.file_sha(dest/part/"crops/index.json"))
    lock(dest/part/"rule.json",policy)
    if out.exists():
        packet=read(out)
        require(packet["rule"]==pin(policy) and packet["sha"]==pin(packet["records"]),
                "Invalid saved candidates")
        return packet["records"]
    model=net.Focus().to(device)
    model.load_state_dict(torch.load(f,map_location="cpu",weights_only=True))
    results=[]
    pending=[]
    def commit():
        batches=[b for _,b in pending if b is not None]
        forecasts=iter(net.infer(model,np.concatenate(batches),device) if batches else [])
        for record,_ in pending:
            candidates=[net.merge(p,next(forecasts)) for p in record["peaks"]]
            ordered=sorted((c for c in candidates if c),key=lambda x:x["score"],reverse=True)
            selected=ordered[0] if ordered and ordered[0]["score"]>policy["limit"] else None
            results.append(dict(key=record["key"],stamp=record["stamp"],group=record["group"],
                      state=record["state"],candidates=ordered,local=selected["box"] if selected else None))
        require(next(forecasts,None) is None,"Unmatched predictions")
        pending.clear()
    for row in training.patches(root,dest,part):
        pending.append(row)
        if len(pending)>=60:
            commit()
    if pending:
        commit()
    index={v["key"]:v for v in results}
    results=[index[x["digest"]] for x in originals]
    lock(out,dict(rule=pin(policy),records=results,sha=pin(results)))
    return results


def reference(dest,part,expected):
    record=read(dest/part/"comparison/reference.json")
    require(record["input"]==expected and pin(record["records"])==record["sha"],
            "Wrong detector comparison")
    return record["records"]


def attach(results,base):
    entries=[]
    for a,b in zip(results,base,strict=True):
        require(all(a[k]==b[k] for k in ("key","stamp","group")),"Clock or image mismatch")
        entries.append(dict(a,dual=b["dual"],both=b["dual"] or a["local"]))
    return entries


def spans(rows,flag,seconds=300):
    """Operator load estimate. Count groups of responses, never infer absence of fire."""
    opened={}
    groups=[]
    for r in rows:
        if not r.get(flag):
            continue
        g,t=r["group"],r["stamp"]
        if g not in opened or t-opened[g]["end"]>seconds:
            opened[g]=dict(group=g,start=t,end=t,frames=0)
            groups.append(opened[g])
        item=opened[g]
        require(t>=item["end"],"Clock went back")
        item.update(end=t,frames=item["frames"]+1)
    return groups


def evaluate(root,dest,part,device):
    output=replay(root,dest,part,device)
    directory=root/"微弱烟羽定位"
    if part in ("watch","clear"):
        base=reference(dest,part,WATCH if part=="watch" else CLEAR)
        rows=attach(output,base)
        for entry,b in zip(rows,base):
            entry.update(alarm=b["alarm"],review=b["review"],detail=b["issue"]=="low_detail")
        report=dict(total=len(rows),available=sum(i["state"]=="ok" for i in rows),
                    groups={k:spans(rows,k) for k in ("alarm","review","detail","local","both")})
        lock(dest/part/"scores.json",report)
        print(part,report["available"],{k:(len(v),sum(i["frames"] for i in v))
                                         for k,v in report["groups"].items()})
        return rows
    if part=="timeline":
        base=old(root,directory)
        rows=attach(output,base)
        for r,b in zip(rows,base):
            r.update(truth=b["truth"],kind=b["kind"],seconds=b["seconds"])
    elif part=="fresh":
        rows=join(attach(output,archive_forecast(root,directory)),
                  read(root/"新增序列/hpwren/truth/labels.json",LABELS))
    else:
        rows=join(attach(output,reference(dest,part,EXTRA)),
                  read(root/"首分钟补标/extra/truth/labels.json",TRUTH))
    scores={k:assess(rows,k) for k in ("dual","local","both")}
    lock(dest/part/"scores.json",scores)
    for k,v in scores.items():
        print(part,k,*[v[name] for name in ("early_views","early_hit","early_center",
                          "views","hit","prior","pre","first_without_prior")])
    return rows


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("dest",type=Path)
    cli.add_argument("parts",nargs="+",choices=PARTS)
    cli.add_argument("--device",choices=["cpu","mps"],default="cpu")
    cli.add_argument("--predict-only",action="store_true")
    args=cli.parse_args()
    for name in args.parts:
        (replay if args.predict_only else evaluate)(args.root,args.dest,name,args.device)
