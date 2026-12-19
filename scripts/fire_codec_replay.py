"""Score only after predictions are frozen. Candidates can only add review cues."""
import argparse
from collections import Counter
from itertools import islice
from io import BytesIO
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import cv2
import torch

from generic_agents.fire_watch_focus import compact
from scripts.fire_codec_baseline import load, PRIMARY, SECONDARY
from scripts.fire_codec_train import ARMS, forecast, init, protocol
from scripts.fire_codec_views import SIZE, evidence, features, groups
from scripts.fire_feature_maps import checked, seal
from scripts.fire_fine_data import manifest, references
from scripts.fire_pair_train import iou
from scripts.fire_prior_cues import require


def live_views(folder, rows):
    """Replay the prior ten minutes only. A channel switch always starts with empty history."""
    for indices in groups(rows):
        cache = {}
        for index in indices:
            row = rows[index]
            now = row['stamp']
            require(not cache or now > max(cache))
            cache = {k:pair for k,pair in cache.items() if now-k<=645}
            earlier = references([pair[0] for pair in cache.values()]+[row])[now]
            current = evidence(folder, row, 'watch')
            state = 'history'
            view = None
            if len(earlier)==2:
                frame = features(current,[cache[k][1] for k in earlier])
                state = 'alignment' if frame is None else 'ok'
                if frame is not None:
                    view = frame[None]
            cache[now] = (row,current)
            yield index, state, view


def predict(root, output, index, days, selection, device):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    folder = output/'fit'
    chosen = json.loads(checked(folder/'selection.json',selection))
    method = json.loads(checked(folder/'method.json',chosen['method']))
    require(method == protocol(index,method['device']) and set(chosen['models'])==set(ARMS))
    nets = {}
    for arm in ARMS:
        info = chosen['models'][arm]
        data = checked(folder/arm/f"model-{info['epoch']:02}.pt",info['weights'])
        net = init(device)
        net.load_state_dict(torch.load(BytesIO(data),weights_only=True,map_location='cpu'))
        nets[arm] = net.eval()
    results = {}
    for part,(images,records) in load(root,output,index,days).items():
        require(all('box' not in r and 't' not in r and 'target' not in r for r in records))
        start = perf_counter()
        rows = [None]*len(records)
        stream = live_views(images,records)
        while batch := list(islice(stream,48)):
            features_batch = [(s,x) for _,s,x in batch]
            guesses = {a:forecast(n,features_batch,device) for a,n in nets.items()}
            for pos,(i,state,_) in enumerate(batch):
                require(rows[i] is None)
                r = records[i]
                rows[i] = dict(digest=r['digest'], watch=r['watch'], state=state,
                               **{arm:guesses[arm][pos] for arm in ARMS})
        require(all(rows))
        print(part,dict(Counter(r['state'] for r in rows)),round(perf_counter()-start,2),flush=True)
        results[part] = rows
    # No labels, base predictions, threshold adjustments or test-dependent adaptations.
    print(seal(output/f'predictions-{device}.json',dict(index=index,days=days,
               selection=selection,device=device,scores=results)))


def merge(base, guesses, thresholds):
    """Never swap an existing location, alarm or follow-up for a candidate."""
    require(base['digest']==guesses['digest'] and base['watch']==guesses['watch'])
    row = dict(cue=base['cue'],alarm=base['alarm'],weak=base['weak'],good=base['good'],
               follow=base['follow'],state=guesses['state'])
    for arm in ARMS:
        p = guesses[arm]
        require(p['state']==guesses['state'])
        above = p['state']=='ok' and p['score']>thresholds[arm]
        extra = None
        if above and base['good'] and not any(base[k] for k in ('cue','alarm','follow')):
            extra = compact(p['box'])
        row[arm] = dict(peak=p.get('box'), above=above, extra=extra, combined=base['cue'] or extra)
    return row


def opportunities(items):
    """Count frame-level additions and distinct positions in time; no task merging implied."""
    result = dict(total=len(items), usable=sum(r['state']=='ok' for r in items),
                  current_and_aligned=sum(r['state']=='ok' and r['good'] for r in items),
                  alarms=sum(r['alarm'] for r in items),weak=sum(r['weak'] for r in items),
                  cues=sum(bool(r['cue']) for r in items))
    for arm in ARMS:
        more = [r for r in items if r[arm]['extra']]
        result[arm] = dict(extra=len(more), already_weak=sum(r['weak'] for r in more),
                           newly_flagged=sum(not r['weak'] for r in more),
                           above=sum(r[arm]['above'] for r in items))
    return result


def geometry(rows, arm):
    """Separate center error from box size after scoring. Neither correction reaches inference."""
    errors, centered, resized, hits = [],0,0,0
    for row in rows:
        peak = row[arm]['peak']
        if not peak:
            continue
        target = row['box']
        delta = [(peak[j]+peak[j+2]-target[j]-target[j+2])*.5 for j in (0,1)]
        errors.append(sum((delta[j]*SIZE[j])**2 for j in (0,1))**.5)
        hits += int(all(abs(delta[j])<=(target[j+2]-target[j])*.5 for j in (0,1)))
        centered += int(iou((target,[v-delta[i%2] for i,v in enumerate(peak)]))>=.5)
        resized += int(iou((target,[v+delta[i%2] for i,v in enumerate(target)]))>=.5)
    return dict(total=len(errors), center_inside=hits, correct_center_only=centered,
                correct_size_only=resized, median_pixels=round(median(errors),2) if errors else None)


def coverage(items):
    """Always keep missing histories and unavailable views in the denominator."""
    def hit(box, r):
        return bool(box and iou((box,r['box']))>=.5)
    def stats(rows):
        return dict(frames=len(rows),groups=len({r['group'] for r in rows}),
                    dates=len({r['event'] for r in rows}))
    out = dict(total=stats(items), usable=stats([r for r in items if r['state']=='ok']),
               existing=stats([r for r in items if hit(r['cue'],r)]))
    for arm in ARMS:
        out[arm] = {key:stats([r for r in items if hit(r[arm][key],r)])
                    for key in ('peak','extra','combined')}
        out[arm]['added'] = stats([r for r in items if r[arm]['extra']])
        out[arm]['geometry'] = geometry(items,arm)
    return out


def report(timeline, days):
    onset = {}
    for r in timeline:
        key = r['event']
        start = r['stamp']-r['t']
        onset[key] = min(onset.get(key,start),start)
    labeled = [r for r in timeline if r.get('box') and r['box_status']=='annotated']
    prior = [r for r in timeline if r['box_status']=='pre_onset']
    require(all(r['t']<0 and not r['box'] for r in prior))
    return dict(quality=dict(Counter(r['state'] for r in timeline)),
                missing=sum(r['box_status'] in ('missing_annotation','omitted') for r in timeline),
                labeled=coverage(labeled),
                early=coverage([r for r in labeled if 0<=r['t']<60]),
                inclusive=coverage([r for r in labeled if 0<=r['t']<=60]),
                first_view=coverage([r for r in labeled if 0<=r['stamp']-onset[r['event']]<60]),
                prior=opportunities(prior),
                before_all=opportunities([r for r in prior if r['stamp']<onset[r['event']]]),
                background=opportunities([r for r in prior if r['stamp']<=onset[r['event']]-300]),
                watch=[opportunities(days[i:i+1440]) for i in range(0,len(days),1440)])


def score(root,output,index,days,selection,device,baseline,predictions):
    chosen = json.loads(checked(output/'fit/selection.json',selection))
    limits = {a:chosen['models'][a]['limit'] for a in ARMS}
    candidate = json.loads(checked(output/f'predictions-{device}.json',predictions))
    reference = json.loads(checked(output/'baseline.json',baseline))
    require(candidate['selection']==selection and candidate['device']==device
            and reference['models']==[PRIMARY,SECONDARY])
    require(all(s['index']==index and s['days']==days for s in (reference,candidate)))
    combined = {}
    for part,(_,records) in load(root,output,index,days).items():
        scores = []
        for record,base,other in zip(records,reference['scores'][part],candidate['scores'][part],strict=True):
            require(record['digest']==base['digest'] and record['watch']==base['watch'])
            scores.append(merge(base,other,limits))
        combined[part] = scores
    labels = manifest(root/'烟羽专用训练/history','timeline')
    timeline = [dict(r,**s) for r,s in zip(labels,combined['timeline'],strict=True)]
    summary = report(timeline,combined['days'])
    print(seal(output/f'result-{device}.json',dict(baseline=baseline,predictions=predictions,
               selection=selection,report=summary)))


if __name__=='__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root',type=Path)
    ap.add_argument('output',type=Path)
    for arg in ('index','days','selection'):
        ap.add_argument('--'+arg,required=True)
    ap.add_argument('--device',choices=('cpu','mps'),required=True)
    ap.add_argument('--baseline')
    ap.add_argument('--predictions')
    args = vars(ap.parse_args())
    if args['baseline'] or args['predictions']:
        require(args['baseline'] and args['predictions'])
        score(**args)
    else:
        args.pop('baseline')
        args.pop('predictions')
        predict(**args)
