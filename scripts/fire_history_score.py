"""Score sealed forecasts on continuous archive views and independent French camera dates."""
import argparse
from collections import Counter,defaultdict
from pathlib import Path
import json
import os

from scripts.fire_history_rank import reconcile,load,predict
from scripts.fire_pair_eval import overlap,normalize,read,freeze
from scripts.fire_pair_background import checked,OUTPUT_SHA256
from scripts.fire_history_views import fingerprint,digest
from scripts.fire_history_transfer import FRENCH_INPUTS,samples
from scripts.fire_history_views import sequence

ANSWERS='446a2c9a4592fc7093fd46523cbf2cb3d31ea90c1af1ede0c950f14ea6b5f708'
TIMELINE='30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc'
METHODS=('dual','extra','combined','leader')


def validate_history(rows,features):
    by_view=defaultdict(list)
    for r in rows:
        by_view[r['group']].append(r)
    expected={}
    for view,items in by_view.items():
        for stamp,window in sequence(sorted(items,key=lambda x:x['stamp'])).items():
            expected[view,stamp]=[r['digest'] for r in window[1:]]
    for f in features:
        if f['previous']!=expected.get((f['group'],f['stamp'])):
            raise ValueError('The selected history changed')


def verified(folder,name,rows):
    out=folder/'history'
    frozen=read(out/(name+'.forecast.json'))
    feature_path=out/(name+'.features.json')
    model=load(folder)
    features=read(feature_path)
    if (frozen['rank']!=fingerprint(model) or frozen['features']!=digest(feature_path)
        or frozen['checksum']!=fingerprint(frozen['outputs'])
        or predict(features,model)!=frozen['outputs']):
        raise ValueError('Forecast must be reproduced before opening labels')
    validate_history(rows,features)
    by_stamp=reconcile(rows,features)
    base=read(out/(name+'.baseline.json'))
    lookup={(r['group'],r['stamp']):r for r in base}
    if len(lookup)!=len(base) or len(base)!=len(rows):
        raise ValueError('Incorrect baseline size')
    original=set()
    results={}
    for item in frozen['outputs']:
        key=item['group'],item['stamp']
        a=lookup[key]
        if not item['key']==a['key']==by_stamp[key]['key'] or item['key'] in original:
            raise ValueError('Mismatched original detector result')
        original.add(item['key'])
        # One returned region for each policy. Never give a method an
        # extra chance by scoring the best overlap among all its proposals.
        results[item['key']]=dict(dual=a['dual'],extra=item['extra'],
            combined=a['dual'] or item['extra'],leader=item['best'],
            score=item['score'],state=item['state'])
    return results


def quality(box,labels):
    if not labels or box is None:
        return 0.
    return max(overlap(normalize(box),normalize(b)) for b in labels)


def summarize(rows):
    def ids(data):
        return {r['event'] for r in data}
    pos=[r for r in rows if r['boxes']]
    neg=[r for r in rows if r['background']]
    if any(r['background'] for r in pos):
        raise ValueError('Conflicting labels')
    report=dict(groups=len(ids(rows)),count=len(rows),positive_groups=len(ids(pos)),positive=len(pos),
        early_groups=len(ids(r for r in pos if r['early'])),background=len(neg),
        quality=dict(Counter(r['p']['state'] for r in rows)),methods={})
    for method in METHODS:
        matches=[r for r in pos if quality(r['p'][method],r['boxes'])>=.5]
        early=[r for r in matches if r['early']]
        false=[r for r in neg if r['p'][method] is not None]
        triggered=[r for r in pos if r['p'][method] is not None]
        report['methods'][method]=dict(located=len(ids(matches)),matched=len(matches),early=len(ids(early)),
            responses=len(ids(triggered)),response_frames=len(triggered),
            prior_dates=len(ids(false)),prior_frames=len(false))
    return report


def california(folder,rows,outputs):
    before=json.loads(checked(folder/'preflight.json',OUTPUT_SHA256))
    keys={r['current']['digest'] for r in before}
    if not keys.issubset(outputs):
        raise ValueError('Missing earlier cases')
    onset={}
    for r in rows:
        e=r['event']
        onset[e]=min(onset.get(e,float('inf')),r['stamp']-r['t'])
    evaluated=[]
    for r in rows:
        labels=[r['box']] if r['box_status']=='annotated' else []
        early=0<=r['stamp']-onset[r['event']]<=60
        evaluated.append(dict(**r,boxes=labels,early=early,p=outputs[r['digest']],
                              background=r['box_status']=='pre_onset'))
    return dict(full=summarize(evaluated),earlier=summarize([r for r in evaluated if r['digest'] in keys]),
                near=summarize([r for r in evaluated if -900<r['t']<0]),
                without_oct6=summarize([r for r in evaluated if r['event']!='20191006']))


def france(source,outputs):
    items=json.loads(checked(source/'inputs.json',FRENCH_INPUTS))
    labels=json.loads(checked(source/'annotations.json',ANSWERS))
    cases=[]
    for r,ref in zip(items,labels,strict=True):
        if not (r['sha256']==ref['sha256'] and r['file']==ref['file'] and ref['boxes']):
            raise ValueError('Changed annotation')
        # Missing history annotations are unknown. One target frame per
        # date cannot establish time to detection or a camera-day rate.
        cases.append(dict(event=r['source_date'],p=outputs[r['sha256']],boxes=ref['boxes'],
                          earlier_boxes=sum(bool(h['boxes']) for h in ref['history']),
                          same=r['same_background'],site=r['site'],early=False,
                          background=False,partition=r['published_split']))
    if len(cases)!=len(outputs):
        raise ValueError('Unexpected evaluation exclusions')
    result={'all':summarize(cases)}
    for column in ('partition','same','site'):
        result[column]={str(v):summarize([r for r in cases if r[column]==v])
                        for v in sorted({r[column] for r in cases})}
    result['history_with_labels']=sum(bool(r['earlier_boxes']) for r in cases)
    return result


def run(folder,source):
    out=folder/'history'
    archive=json.loads(checked(out/'timeline.json',TIMELINE))
    transfer=read(out/'external.inputs.json')
    if transfer!=samples(source,folder):
        raise ValueError('Reference timeline changed')
    ca=verified(folder,'test',archive)
    fr=verified(folder,'external',transfer)
    scores=dict(california=california(folder,archive,ca),france=france(source,fr))
    freeze(out/'score.json',scores)
    for title,group in [('ca',scores['california']['full']),('matched_prior',scores['california']['earlier']),
                        ('external',scores['france']['all'])]:
        print(title,group['positive_groups'],group['background'],group['quality'],
              {k:(m['located'],m['early'],m['prior_frames']) for k,m in group['methods'].items()})


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    p.add_argument('source',type=Path)
    run(**vars(p.parse_args()))
