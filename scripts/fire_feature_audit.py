"""Compare frozen decisions, without sending historical frames to a live workspace."""
from pathlib import Path
import argparse
import json
import os

from scripts import fire_crop_localization as old, fire_feature_maps as maps
from scripts import fire_feature_predict as policy, fire_feature_rank as fit
from scripts.fire_onset_rank import iou

LEDGER='279eae5414a03a22159ed93c99cd18da677a78503c558583467ccb467f6176fa'


def screens(folder):
    root=folder/'replay'
    receipts=json.loads(maps.checked(root/'frozen.json',LEDGER))
    plan=json.loads(maps.checked(root/'plan.json',receipts['plan']))
    if plan['limits']!=policy.LIMITS or plan['weights']!=policy.WEIGHTS:
        raise ValueError('Changed decision rule')
    batches={}
    for part,sha in receipts['files'].items():
        body=json.loads(maps.checked(root/(part+'.json'),sha))
        if body['plan']!=receipts['plan']:
            raise ValueError('Different prediction plan')
        records=body['rows']
        bykey={x['key']:x for x in records}
        if len(bykey)!=len(records):
            raise ValueError('Duplicate frame in ledger')
        batches[part]=bykey
    return batches


def blind_groups(root,rows):
    # Used only after scoring. A group with no full-frame alert *and* no crop in labeled frames.
    base=root/'事故核对/单次放大定位'
    combined={}
    for name in ['predictions','extended']:
        combined.update(json.loads((base/(name+'.json')).read_bytes())['rows'])
    if old.semantic_pin(combined)!=old.EXPECTED_LEDGERS['expanded']:
        raise ValueError('Different reference crops')
    early=[r for r in rows if r['truth'] and 0<=r['seconds']<=60]
    return ({r['group'] for r in early}
            - {r['group'] for r in early if r['base'] or combined.get(r['key'],{}).get('response')})


def at(item,mode,style='spread',filter_score=True):
    if not item['output']:
        return None
    pred=item['output'][mode]
    if filter_score and pred['score']<policy.LIMITS[mode]:
        return None
    return pred[style]


def measure(rows):
    result=old.assess(rows)
    before={r['group'] for r in rows if r['kind']=='pre_onset' and r['reported']}
    early=[r for r in rows if r['truth'] and 0<=r['seconds']<=60]
    highlighted=[r for r in early if r['reported']]
    unassisted=[r for r in highlighted if not r['base']]
    correct=[r for r in highlighted if max(iou(r['reported'],b) for b in r['truth'])>=.5]
    reached={r['group'] for r in correct}
    weak={r['group'] for r in early if r['weak']}
    if result['early_hits']!=len(reached):
        raise ValueError('Early grouping changed')
    keys=('views','hits','early_views','early_hits','early_no_prior','daily_hints','daily','spans','pre','prior')
    return dict({k:result[k] for k in keys},
                eligible=len(early),suggested=len(highlighted),extra_frames=len(unassisted),
                localized=len(correct),weak=len(weak),weak_hits=len(reached&weak),
                strict=len({r['group'] for r in correct if r['seconds']<60}),
                weak_strict=len({r['group'] for r in correct if r['seconds']<60 and r['weak']}),
                strict_no_prior=len({r['group'] for r in correct if r['seconds']<60}-before),
                dates=len({r['group'][:8] for r in early}),
                times=sorted(result['early_seconds'].values()))


def calibration(root,bykey):
    labels=maps.manifest(root,'valid',labels=True)
    eligible=fit.eligible(labels)
    rows=[r for r in labels if r['digest'] in eligible and r['site'] in ('bl','mg')
          and bykey[r['digest']]['refs']]
    result={}
    for mode in fit.MODES:
        for style in ('peak','vote','spread'):
            reported=[(r,at(bykey[r['digest']],mode,style)) for r in rows]
            result[mode+'_'+style]=dict(
                hit=sum(bool(b and r['box'] and iou(b,r['box'])>=.5) for r,b in reported),
                prior=sum(bool(b and not r['box']) for r,b in reported))
    return result


def run(root,folder):
    batches=screens(folder)
    frames=old.exposures(root)[0]
    rows=old.labeled(root,frames)
    weak=blind_groups(root,rows)
    seen=set(fit.boundaries(root)['seen_sites'])
    data={}
    new=[]
    for r in rows:
        key=r['key']
        item=batches[r['part']].pop(key)
        data[key]=item
        new.append(dict(r,weak=r['group'] in weak,refs=item['refs'],
            temporal=at(item,'temporal'),best=at(item,'temporal',filter_score=False)))
    if any(batches[k] for k in maps.SOURCES):
        raise ValueError('Unmatched predictions')
    output=maps.seal(folder/'audit.json',dict(ledger=LEDGER,rows=new))
    print('audit',output,flush=True)
    unseen={r['digest'] for k in maps.SOURCES for r in maps.manifest(root,k) if r['site'] not in seen}
    summaries={}
    holdout={}
    for mode in ('base',*fit.MODES):
        for style in (['base'] if mode=='base' else ['peak','vote','spread']):
            name=mode if mode=='base' else mode+'_'+style
            measured=[dict(r,reported=r['base'] or (None if mode=='base' else at(data[r['key']],mode,style)))
                      for r in new]
            summaries[name]=measure(measured)
            holdout[name]=measure([r for r in measured if r['key'] in unseen])
            print(name,*(summaries[name][f] for f in
                ('early_hits','strict','weak_hits','early_no_prior','hits','prior','daily_hints','spans')))
    result=dict(metrics=summaries,unseen_site=holdout,calibration=calibration(root,batches['valid']),
                audit=output,ledger=LEDGER)
    print('assessment',maps.seal(folder/'assessment.json',result))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    run(args.root,args.folder)
