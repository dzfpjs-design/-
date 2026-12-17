"""One returned region, same observed frames. Keep confirmed controls separate from archive backgrounds."""
import argparse
from pathlib import Path
import os
from statistics import median

from scripts.fire_vision_predict import read,run
from scripts.fire_fine_score import evaluate
from scripts.fire_pair_data import freeze
from scripts.fire_localization import normalize,overlap
from scripts.fire_sage import evaluate_inputs, fingerprint
from scripts.fire_sage_score import verify as verify_pair

POLICIES = ('dual','fine','vision','augmented','paired','corroborated','sage')


def center(box,truth):
    if not box:
        return False
    a,b,c,d=normalize(box)
    return any(a<=(l+r)/2<=c and b<=(t+y)/2<=d for l,t,r,y in truth)


def fit(box,truth):
    return bool(box and any(overlap(normalize(box),normalize(gt))>=.5 for gt in truth))


def combine(base,vision,paired):
    # Confirmation is measured independently. A review never cancels the first signal.
    return dict(dual=base,vision=vision,augmented=base or vision,paired=base or paired,
                corroborated=base if base and vision and overlap(base,vision)>=.2 else None)


def compare(cases):
    positive=[c for c in cases if c['gt']]
    pre=[c for c in cases if c['pre']]
    if any(c['pre'] for c in positive):
        raise ValueError('Reference status conflict')
    def distinct(data):
        return len({c['group'] for c in data})
    result=dict(frames=len(cases),positive=len(positive),groups=distinct(positive),pre=len(pre))
    for label in POLICIES:
        found=[c for c in positive if fit(c[label],c['gt'])]
        centered=[c for c in positive if center(c[label],c['gt'])]
        reports=[c for c in positive if c[label]]
        before=[c for c in pre if c[label]]
        area=[(box[2]-box[0])*(box[3]-box[1]) for c in reports if (box:=c[label])]
        result[label]=dict(hit=distinct(found),covered=distinct(centered),response=distinct(reports),
                           hit_frames=len(found),covered_frames=len(centered),response_frames=len(reports),
                           before=len(before),before_views=distinct(before),median_area=median(area) if area else None)
    return result


def support(rows):
    # A missing reference is an abstention. Do not turn an unavailable
    # detector into a zero-false-positive result for downstream readers.
    report={}
    for method in POLICIES:
        valid=[r for r in rows if (r.get('fine_ready') if method=='fine'
               else r.get('eligible') if method=='sage'
               else r['t'] is not None if method=='paired' else True)]
        report[method]=dict(available=len(valid),missing=len(rows)-len(valid),
                            metrics=compare(valid)[method] if valid else None)
    return report


def sage_outputs(root,inputs,name):
    version,idx=evaluate_inputs(inputs,name)
    frozen=read(root/'SmokeyNet'/(name+'.forecast.json'))
    summary=read(root/'SmokeyNet'/(name+'.score.json'))
    predictions=frozen['outputs']
    if (fingerprint(predictions)!=frozen['checksum'] or summary['forecast']!=frozen['checksum']
        or frozen['plan']['input_digest']!=version):
        raise ValueError('Changed external decision')
    for record,(now,before) in zip(predictions,idx,strict=True):
        verify_pair(record,now,before)
    return {r['key']:r for r in predictions}


def compare_all(root,work):
    exp=root/'烟羽专用训练'
    history=exp/'history'
    first=exp/'fine1'
    fr=root/'追加日期'
    controls=root/'外部干扰'
    head=work/'local'
    run(root,work,read(head/'experiment.json')['device'],True)
    _,forecasts=evaluate(history,first,root/'外部烟羽',fr,controls)
    summary={}
    examples={}
    for mode in ('timeline','external.inputs','new','controls'):
        selected=read(head/(mode+'.decisions.json'))['rows']
        picks={r['key']:r for r in selected}
        sage={}
        if mode=='timeline':
            sage=sage_outputs(root,history/'timeline.json','window')
        elif mode=='new':
            sage=sage_outputs(root,fr/'inputs.json','france50')
        rows=[]
        if mode=='controls':
            for r,p in zip(read(controls/'manifest.json'),read(first/'controls.json'),strict=True):
                k=r['sha256']
                if p['key']!=k:
                    raise ValueError('Unrelated control')
                prediction=picks.pop(k)
                rows.append(dict(key=k,group=r['group'],gt=[],pre=True,site=r['site'],
                    same_view=r['same_view_as_positive'],t=None,sage=None,fine=None,eligible=False,
                    **combine(p['review'],prediction['single'],None)))
        else:
            for item in forecasts[mode]:
                r=item['row']
                key=r['digest']
                p=picks.pop(key)
                other=sage.get(key,{})
                eligible=other.get('dt') is not None
                rows.append(dict(key=key,group=r['group'],gt=item['boxes'],pre=item['background'],
                    site=r['site'],t=r.get('t'),eligible=eligible,exact=other.get('dt')==60,
                    sage=other.get('best'),fine=item['fine'], fine_ready=item['state']=='ready',
                    **combine(item['dual'],p['single'],p['paired'])))
        if picks or len(rows)!=len(selected):
            raise ValueError('Sample loss')
        examples[mode]=rows
        summary[mode]=compare(rows)
        if mode=='controls':
            summary['matched_views']=compare([r for r in rows if r['same_view']])
        if sage:
            subset=[r for r in rows if r['eligible']]
            summary[mode+'_sage']=compare(subset)
            summary[mode+'_exact']=compare([r for r in subset if r['exact']])
            summary[mode+'_all_ready']=compare([r for r in subset if r['fine_ready']])
        if mode=='timeline':
            early=[r for r in rows if r['gt'] and 0<=r['t']<=60]
            summary['early']=compare(early)
            summary['early_sage']=compare([r for r in early if r['eligible']])
            summary['early_all_ready']=compare([r for r in early if r['eligible'] and r['fine_ready']])
    freeze(head/'support.json',{k:support(v) for k,v in examples.items()})
    freeze(head/'comparison.json',summary)
    freeze(head/'review.json',examples)
    return summary


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('work',type=Path)
    result=compare_all(**vars(p.parse_args()))
    for k,r in result.items():
        if k in ('early','timeline','controls','new','external.inputs'):
            print(k,r['groups'],r['pre'],*((r[m]['hit'],r[m]['before']) for m in POLICIES))
