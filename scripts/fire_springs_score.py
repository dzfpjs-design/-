"""Temporal audit on two 20-minute windows from ONE fire; never a first-smoke label."""
import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path

from scripts import fire_multibox_score as study, fire_multibox_replay as replay
from scripts import fire_springs_source as source, fire_springs_replay as video
from scripts.fire_feature_maps import digest, checked, seal
from scripts.fire_onset import require
from scripts.fire_track_truth import LP, OM


def load(root, out, pin):
    folder=out/'springs'
    index=json.loads(checked(folder/'index.json',pin))
    require(index['source']==source.MANIFEST and
            index['procedure']==digest(Path(video.__file__).read_bytes()),'Wrong window')
    prior=out/'predictions'
    base=json.loads(checked(prior/'index.json',index['previous']))
    require(index['spec']==base['spec'] and
            json.loads(checked(prior/'spec.json',index['spec']))==replay.snapshot(), 'Incompatible model')
    exposures=source.load(root,folder)
    frames={}
    results={}
    rows=[]
    files=dict(index['files'])
    inputs=dict(index['inputs'])
    last=None
    segment=0
    for item in exposures:
        key=item['sha']
        meta=inputs.pop(key)
        gateway=meta['images'][0]
        require(len(meta['images'])==5 and meta['size']==list(replay.controls.NATIVE)
                and item['known']==(key in base['joins']['archive']), 'Untracked input')
        if item['known']:
            require(base['joins']['archive'][key]==gateway and base['files'][gateway]==files[gateway],
                    'Previous exposure changed')
        else:
            require(gateway not in base['files'], 'Unexpected overlap')
        photo=checked(folder/'views'/key/'0.jpg', gateway)
        for i,checksum in enumerate(meta['images'][1:],1):
            checked(folder/'views'/key/f'{i}.jpg',checksum)
        data=replay.controls.checkpoint((prior if item['known'] else folder)/'rows'/(gateway+'.json'))
        require(digest(data)==files.pop(gateway), 'Changed candidate')
        record=results[gateway]=json.loads(data)
        replay.validate(record,meta,index['spec'])
        if last and last['group']==item['group']:
            dt=item['stamp']-last['stamp']
            require(dt>0, 'Unordered exposure')
            if dt>65:
                segment+=1
        else:
            segment+=1
        last=item
        frames[key]={k:v for k,v in item.items() if k!='raw'}
        public=dict(id=key,camera=item['group'],group=item['group'],window=segment,stamp=item['stamp'])
        rows.append((public,[[h['peak'] for h in view] for view in record['views']],photo))
    require(not files and not inputs and len(rows)==38 and segment==6, 'Different clock coverage')
    return frames,rows,results


def band(meta, box):
    """Reference only, never passed to a predictor. Avoid inferring which column survived."""
    x=(box[0]+box[2])/2
    if meta['group']==OM:
        if .40<=x<=.45:
            return 'west'
        if .55<=x<=.62:
            return 'east'
    if meta['group']==LP:
        if .54<=x<=.58:
            return 'distant'
        if meta['offset']>=720 and .24<=x<.32:
            return None  # The released label now spans the formerly separate regions.
        if .25<=x<.29:
            return 'left'
        if .295<=x<=.32:
            return 'right'
    raise ValueError('Unknown camera reference')


def transitions(frames):
    stats=Counter()
    pairs=[]
    previous=None
    for frame in frames.values():
        old,previous=previous,frame
        if not old or old['group']!=frame['group']:
            continue
        dt=frame['stamp']-old['stamp']
        require(dt>0,'Wrong clock order')
        if dt>65:
            stats['gap']+=1
            continue
        if not old['boxes'] or not frame['boxes']:
            stats['missing_label']+=1
            continue
        pool='known' if old['known'] and frame['known'] else (
            'added' if not old['known'] and not frame['known'] else 'mixed')
        stats[pool]+=1
        left,right=([band(m,b) for b in m['boxes']] for m in (old,frame))
        require(len(set(left))==len(left) and len(set(right))==len(right), 'Ambiguous bands')
        for i,j in product(range(len(left)),range(len(right))):
            if left[i] is None or right[j] is None:
                stats['ambiguous_combinations']+=1
                continue
            pairs.append(dict(a=dict(digest=old['sha'],index=i),b=dict(digest=frame['sha'],index=j),
                              same_plume=left[i]==right[j],dt=dt,pool=pool))
    return pairs,stats


def run(root, out, pin):
    frames,rows,results=load(root,out,pin)
    photos={meta['id']:photo for meta,_,photo in rows}
    joins={key:digest(photo) for key,photo in photos.items()}
    predictions,_=study.compare(rows,joins,results)
    code=[digest(Path(m.__file__).read_bytes()) for m in (source,study,study.policy,study.prior,study.runtime)]
    directory=out/'springs'
    frozen=seal(directory/'selections.json',dict(source=pin,code=code,
                procedure=digest(Path(__file__).read_bytes()),predictions=predictions))
    methods=study.by_method(predictions)
    truth={k:dict(v,pool='known' if v['known'] else ('added_multi' if len(v['boxes'])>1 else 'added_single'))
           for k,v in frames.items() if v['boxes']}
    require(len(truth)==35 and sum(v['pool']=='added_multi' for v in truth.values())==13,
            'Different labelled set')
    pairs,clock=transitions(frames)
    scored={}
    for pool in ('known','mixed','added'):
        subset=[row for row in pairs if row['pool']==pool]
        if subset:
            scoped={name:{k:values[k] for k in truth} for name,values in methods.items()}
            report=study.prior.score_archive(truth,photos,subset,scoped)
            scored[pool]={k:r['pairs'] for k,r in report.items()}
    require(scored['known']['primary']['same']==14,'Original pairs changed')
    return seal(directory/'score.json',dict(selections=frozen,clock=clock,transitions=scored,
            localized=study.localization(truth,methods),upper=study.bounds(truth,joins,results),
            workload=study.workload(predictions)))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('output',type=Path)
    cli.add_argument('pin')
    args=cli.parse_args()
    print(run(args.root,args.output,args.pin))
