"""Compare top-only and multi-box policies on identical tensors and camera timelines."""
import argparse
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from generic_agents import fire_area_match as runtime
from scripts import fire_area_match_score as area, fire_continuity_score as prior
from scripts import fire_multibox_regions as policy, fire_multibox_replay as replay
from scripts import fire_position_audit as audit, fire_position_comparison as pc
from scripts import fire_track_score as track
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import require


def baseline(views):
    """Full-view alarm used only to count workload on interference and mask sets."""
    score,box = views[0][0]
    require(score<.5 or box, 'Alarm without a position')
    return [dict(box=box, score=score)] if score>=.5 else []


def drift(recorded, current):
    counts=Counter()
    for i,(left,right) in enumerate(zip(recorded,current,strict=True)):
        for j,((s,b),output) in enumerate(zip(left,right,strict=True)):
            t,c = output['peak']
            counts.update(heads=1, different_score=int(abs(s-t)>.0001),
                          different_box=int((b is None)!=(c is None) or
                          bool(b and c and max(abs(x-y) for x,y in zip(b,c,strict=True))>.0001)),
                          changed_at_half=int((s>=.5)!=(t>=.5)))
            if i==j==0:
                counts.update(main=int((s>=.5)!=(t>=.5)))
    return counts


def compare(rows, joins, results, originals=None):
    """Pass only a verified immediate predecessor, never future detections or truth."""
    last = None
    predictions = {}
    changes = Counter()
    for meta, recorded, raw in rows:
        key = meta['id']
        require(key not in predictions and joins[key]==digest(raw), 'Detached gateway JPEG')
        views = results[joins[key]]['views']
        changes.update(drift(recorded,views))
        fixed = baseline(recorded) if originals is None else originals[key]
        require(bool(fixed)==(recorded[0][0][0]>=.5), 'Baseline changed')
        with Image.open(BytesIO(raw)) as image:
            options = policy.decide(fixed,views,image.size)
        before = {}
        if last is not None:
            old,photo,previous = last
            if pc.rule.stable(old,meta,photo,raw) and runtime.compatible(photo,raw):
                before = previous
        for name in ('peak_near','all_near','all_strong'):
            options[name+'_repeat'] = policy.repeat(before.get(name),options[name],fixed)
        # Count separate positions only after an original primary alarm. No new alert frame.
        options['on_alarm'] = options['all_near'] if fixed else []
        require(all(p[:len(fixed)]==fixed for p in options.values()), 'Lost primary evidence')
        last = meta,raw,options
        predictions[key] = options
    require(predictions and predictions.keys()==joins.keys(), 'Incomplete trial')
    return predictions,changes


def by_method(predictions):
    methods = list(next(iter(predictions.values())))
    require(all(list(p)==methods for p in predictions.values()), 'Inconsistent trial arms')
    return {name:{k:p[name] for k,p in predictions.items()} for name in methods}


def workload(predictions):
    """Count new boxes even on previously alerted frames."""
    stats = defaultdict(Counter)
    for choices in predictions.values():
        n = len(choices['primary'])
        for name,items in choices.items():
            delta = len(items)-n
            require(delta>=0, 'Original removed')
            stats[name].update(frames=1, base=int(n>0), new_frames=int(not n and delta>0),
                               more_on_alarm=int(n>0 and delta>0), extra_boxes=delta,
                               extra_on_alarm=delta if n else 0)
    return stats


def bounds(frames, joins, results):
    """Optimistic one-to-one coverage, never used for selection or event scoring."""
    totals=defaultdict(Counter)
    for key,frame in frames.items():
        views=results[joins[key]]['views']
        for top,tag in ((True,'peak'),(False,'all')):
            items=list(policy.proposals(views,top=top))
            for threshold in (.5,.2,.05):
                retained=[dict(score=p.score,box=p.box) for p in items if p.score>=threshold]
                hits=len(track.match(frame['boxes'],retained))
                for name in ('total',frame['pool']):
                    totals[f'{name}/{tag}/{threshold}'].update(targets=len(frame['boxes']),
                                                             matched=hits,boxes=len(retained))
    return totals


def localization(frames,methods):
    result=defaultdict(lambda:defaultdict(Counter))
    for k,v in frames.items():
        boxes=v['boxes']
        n=len(boxes)
        fixed=methods['primary'][k]
        first=track.match(boxes,fixed)
        for name,lookup in methods.items():
            chosen=lookup[k]
            match=track.match(boxes,chosen)
            require(len(match)>=len(first), 'Reduced cardinality')
            extras=chosen[len(fixed):]
            for group in ('total',v['pool'],'multi' if n>1 else 'single'):
                result[group][name].update(frames=1,truth=n,boxes=len(chosen),hits=len(match),
                    full=int(len(match)==n), two=int(len(match)>=2),
                    off=len(chosen)-len(match), extras=len(extras),gain=len(match)-len(first),
                    on_alarm_gain=len(match)-len(first) if fixed else 0,
                    on_alarm_extras=len(extras) if fixed else 0,
                    changed_identity=len(set(first)-set(match)),
                    lower_rank=sum(any(rank>0 for _,_,rank in p['witnesses']) for p in extras))
    return result


def masks(root, rows, predictions):
    """Independent mask center check. Multiple centers do not imply multiple fires."""
    stats=defaultdict(Counter)
    source=audit.vn.masks(root,pc.VN_SOURCE)
    for (meta,_,_),(key,mask) in zip(rows,source,strict=True):
        require(key==meta['id'], 'Detached mask')
        image,status=pc.thai.annotation(mask,(meta['width'],meta['height']))
        for name,items in predictions[key].items():
            if status!='valid':
                stats[name].update(unscored=1)
                continue
            good=sum(bool(pc.au.compare(image,v['box'])['centered']) for v in items)
            stats[name].update(frames=1,boxes=len(items),centered=good,
                               frames_hit=int(good>0),off=len(items)-good)
    return stats


def score(root, previous, output, pin):
    joins,results = replay.read(root,previous,output/'predictions',pin)
    predictions, differences = {},{}
    frames,photos,originals,relations = area.load(root)
    for part in replay.COUNTS:
        rows = (list(replay.controls.ordered(root,previous/'timeline',replay.controls.ORIGINAL))
                if part=='timeline' else list(pc.ordered(root,part,pc.REFERENCE[part])))
        predictions[part],differences[part]=compare(rows,joins[part],results,
                                                    originals if part=='archive' else None)
        if part=='vn':
            mask_rows=rows
    sources={m.__name__:digest(Path(m.__file__).read_bytes()) for m in
             (policy,area,prior,runtime,track,pc.rule)}
    sealed=seal(output/'decisions.json',dict(model=pin,code=sources,
                 procedure=digest(Path(__file__).read_bytes()),predictions=predictions))
    methods=by_method(predictions['archive'])
    subset={n: {k:d for k,d in picks.items() if frames[k]['pool']=='concurrent'}
            for n,picks in methods.items()}
    cameras={k:f for k,f in frames.items() if f['pool']=='concurrent'}
    simultaneous=prior.score_archive(cameras,photos,[q for q in relations if q['pool']=='concurrent'],subset)
    all_pairs=prior.score_archive(frames,photos,relations,methods)
    require(all_pairs['primary']['pairs']['correct']==21 and
            simultaneous['primary']['pairs']['same']==14,'Different baseline')
    times=[row['ms'] for row in results.values()]
    return seal(output/'score.json',dict(decisions=sealed,drift=differences,
        count=len(results), inference_ms=np.round(np.percentile(times,[50,95]),2).tolist(),
        nms_limit=sum(len(h['proposals'])==32 for r in results.values() for v in r['views'] for h in v),
        upper=bounds(frames,joins['archive'],results), locations=localization(frames,methods),
        pairs=all_pairs, concurrent=simultaneous, masks=masks(root,mask_rows,predictions['vn']),
        controls={p:workload(predictions[p]) for p in ('stress','timeline')}))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('previous',type=Path)
    cli.add_argument('output',type=Path)
    cli.add_argument('index')
    args=cli.parse_args()
    print(score(args.root,args.previous,args.output,args.index))
