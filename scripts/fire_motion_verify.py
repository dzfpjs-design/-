"""Recompute checkpoint choices and quantify localization gains and regressions."""
from pathlib import Path
import argparse
import os
import torch

from scripts import fire_motion_edges as edges,fire_motion_report as report
from scripts.fire_motion_report import clips,replay,read,require,archive
from scripts.fire_onset import serialize,fingerprint
from scripts.fire_onset_rank import iou

PREDICTIONS='48e6805776c07f57a5426245a2f3c33c2a0deac5d5984650e6b06e2de97ea2c8'
EDGES='7bc57bbab53670f6dfa3366b19363e3210ec90dfa1841c777d946017dd3db5fe'
BASE='e8b8f33e83071b355cd2c290db19d71f27d7f41d72048d4c2a98a7f0e2cc15ed'


def calibration(root):
    folder=root/clips.HOME/'fit'
    chosen=read(folder/'selected.json',replay.SELECTED)
    protocol=read(folder/'plan.json',chosen['plan'])
    fit=replay.fit
    require(fit.plan(root,protocol['device'])==protocol,'Development data mismatch')
    truth=clips.maps.manifest(root,'valid',True)
    include=fit.prior.eligible(truth)
    labels={r['digest']:r for r in truth}
    rows=[labels[r['key']] for r in clips.read(root,'valid')[1] if r['key'] in include and r['state']=='ok']
    validation=[(None,r['box'],r['t']) for r in rows]
    keep=[i for i,r in enumerate(rows) if r['target']]
    for r in clips.read(root,'ridge')[1]:
        if r['state']=='ok':
            keep.append(len(validation))
            validation.append((None,None,None))
    full=[]
    strict=[]
    for epoch in fit.CHECKS:
        entry=read(folder/(str(epoch)+'.json'))
        require(entry['plan']==chosen['plan'] and entry['epoch']==epoch,'Stale calibration')
        path=folder/(str(epoch)+'.pt')
        require(entry['checkpoint']==clips.source.file_sha(path),'Weights have changed')
        scores=read(folder/(str(epoch)+'-calibration.json'),entry['scores'])
        require(fit.calibrate(validation,scores)==entry['calibration'],'Calibration mismatch')
        full.append(entry)
        strict.append(dict(epoch=epoch,**fit.calibrate([validation[i] for i in keep],[scores[i] for i in keep])))
    require(max(full,key=lambda row:row['calibration']['rank'])==chosen,'Wrong calibration winner')
    return max(strict,key=lambda row:row['rank'])


def restore(root,device):
    folder=root/clips.HOME/'edges'
    choice=read(folder/'selected.json',EDGES)
    spec=read(folder/'plan.json',choice['chosen']['plan'])
    require(spec==edges.protocol(root,spec['device']),'Changed refinement model')
    _,boxes,tags=edges.validation(root)
    require(edges.measure(tags,boxes)==choice['original'],'Base comparison changed')
    model=edges.edge.Bounds()
    history=[]
    for e in edges.CHECKS:
        info=read(folder/(str(e)+'.json'))
        state=replay.fit.restore(folder/(str(e)+'.pt'),info['checkpoint'])
        require(info['plan']==state['plan']==choice['chosen']['plan'] and info['epoch']==state['epoch']==e,
                'Invalid refinement checkpoint')
        require(edges.measure(tags,state['predictions'])==info['quality'],'Incorrect selection')
        history.append(info)
        if e==choice['chosen']['epoch']:
            model.load_state_dict(state['weights'])
    require(max(history,key=lambda i:i['quality'])==choice['chosen'] and choice['improved']
            and choice['chosen']['quality']>choice['original'],'No valid boundary model')
    return model.eval().to(device)


def transitions(original,corrected):
    return dict(kept=len(original & corrected),lost=len(original-corrected),gained=len(corrected-original))


def compare(rows,silent):
    scores=report.archived(rows,'refined',silent)
    def hits(items,method):
        return {r['group'] for r in items if report.valid(r,r['signals'][method])}
    early=[r for r in rows if r['truth'] and 0<=r['seconds']<=60]
    active=[r for r in early if r['signals']['ordered']]
    def centered(r):
        l,t,x,b=r['signals']['ordered']
        return any(a<=(l+x)/2<=c and y<=(t+b)/2<=d for a,y,c,d in r['truth'])
    require(all((not r['base'] or r['signals']['refined']==r['base'])
                and bool(r['signals']['refined'])==bool(r['signals']['joint']) for r in rows),
            'Refinement changed original timing or location')
    return dict(score=scores,centered=len({r['group'] for r in active if centered(r)}),
                early=transitions(hits(early,'joint'),hits(early,'refined')),
                full=transitions(hits(rows,'joint'),hits(rows,'refined')))


def run(root,device):
    torch.set_num_threads(2)
    clips.init()
    home=root/clips.HOME
    initial=read(home/'summary.json',BASE)
    require(report.audit(root,PREDICTIONS)==initial,'Inconsistent archived baseline')
    strict=calibration(root)
    model=restore(root,device)
    all_rows=read(root/'时序特征定位/audit.json',report.photos.AUDIT)['rows']
    scores=[]
    estimates=[]
    for part in clips.maps.SOURCES:
        data=[r for r in all_rows if r['part']==part]
        frames,entries=clips.read(root,part)
        predicted=read(home/'replay'/(part+'.json'))['rows']
        rows=[report.align(f,s,b,initial['cutoff']) for f,s,b in zip(frames,predicted,data,strict=True)]
        ids=[i for i,r in enumerate(rows) if not r['base'] and r['signals']['ordered']]
        for i in range(0,len(ids),16):
            active=ids[i:i+16]
            pictures=[clips.load(home/part,entries[j]) for j in active]
            proposals=[rows[j]['signals']['ordered'] for j in active]
            for j,box in zip(active,edges.refine(model,pictures,proposals,device),strict=True):
                require(report.photos.valid(box),'Invalid extent')
                rows[j]['signals']['refined']=box
                estimates.append(dict(key=rows[j]['key'],box=box))
        for row in rows:
            row['signals'].setdefault('refined',row['base'])
        scores.extend(rows)
    data=read(root/'高敏烟雾/first-minute.json',report.SILENT)['groups']
    silent={g['group'] for g in data if g['state']=='silent'}
    result=compare(scores,silent)
    before=initial['archive']['joint']
    require(all(before[k]==result['score'][k] for k in ('prior','daily_hints','spans','triggered')),
            'Exposure count changed')
    selection=read(home/'fit/selected.json',replay.SELECTED)
    users=set(read(home/'fit/plan.json',selection['plan'])['split']['seen_sites'])
    def seen(r):
        return r['group'].rsplit('_',1)[1].split('-')[0] in users
    for flag,key in ((True,'known_site'),(False,'other_site')):
        group=[r for r in scores if r['kind']!='continuous' and seen(r)==flag]
        result[key]={k:report.archived(group,k,silent) for k in ('base','joint','refined')}
    return dict(base=BASE,weights=EDGES,implementation=clips.source.file_sha(Path(__file__)),strict=strict,
                result=result,outputs=estimates)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--device',default='mps',choices=['mps','cpu'])
    args=parser.parse_args()
    root=args.root.resolve()
    print(clips.maps.seal(root/clips.HOME/'refined.json',run(root,args.device)))
