"""Require corroboration by local image change at the proposed box; never suppress an existing signal."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
import argparse
import json
import os

import cv2
import numpy as np

from scripts import fire_feature_maps as maps, fire_feature_audit as audit
from scripts import fire_feature_transfer as transfer, fire_rise_inputs as history
from scripts import fire_lens_series as lens
from scripts.fire_plume_inputs import partition
from scripts.fire_onset_rank import iou

EXTERNAL='67b2bf14cfab2e61f2566092593f7174ca658428df484091d82c5d11ec7f6bc1'
GALLERY='6b7e245a077d4c82ce79083d2482d631235bf0310ae87fe7eef3842d94364463'
RULES=('direct','brighter','either')


def decide(base, proposed, contrast, mode):
    if mode not in RULES:
        raise ValueError('Unknown policy')
    if base is not None:
        return base
    if proposed is None or mode=='direct':
        return proposed
    if contrast is None or not np.isfinite(contrast):
        return None
    return proposed if (contrast if mode=='brighter' else abs(contrast))>=3.0 else None


def verify(out, data, source, seq, look, lock):
    name=maps.digest(seq[0]['group'].encode())[:24]
    file=out/data/(name+'.json')
    if file.is_file():
        old=json.loads(file.read_bytes())
        if old['plan']!=lock or old['digest']!=maps.digest(json.dumps(
                old['items'],sort_keys=True).encode()):
            raise ValueError('Changed image review checkpoint')
        return old['items']

    @lru_cache(maxsize=12)
    def frame(i):
        return history.decode(source,seq[i])

    values={}
    for k,s in enumerate(seq):
        key=s['digest']
        rec=look[key]
        proposal=audit.at(rec,'temporal')
        if proposal is None:
            continue
        ids=history.history(seq,k)
        if not ids or rec['refs']!=[seq[i]['digest'] for i in ids]:
            raise ValueError('Mismatched causal references')
        image=history.foreground(frame(k),[frame(i) for i in ids])
        deviation=None
        if image is not None:
            change=np.sort(image[:,:,3:6],axis=2)[:,:,1]
            deviation=lens.contrast(change,proposal)
        values[key]=dict(value=deviation,registered=image is not None)
    maps.seal(file,dict(plan=lock,items=values,digest=maps.digest(json.dumps(values,sort_keys=True).encode())))
    return values


def run(root,folder,workers):
    cv2.setNumThreads(1)
    other=root/'新时序盲样'
    out=folder/'image_check'
    batches=audit.screens(folder)
    remote=json.loads(maps.checked(folder/'external/predictions.json',EXTERNAL))['rows']
    batches['external']={r['key']:r for r in remote}
    plan=maps.seal(out/'plan.json',dict(ledger=audit.LEDGER,secondary=EXTERNAL,
        sources=[maps.digest(Path(path).read_bytes()) for path in (__file__,history.__file__,lens.__file__)],
        policies=RULES,minimum=3))
    results={}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for part,look in batches.items():
            if part=='external':
                entries=transfer.inputs(other)
                base=other
            else:
                entries=maps.manifest(root,part)
                base=root/maps.FILES[part][0]
            groups=partition(entries)
            futures=[executor.submit(verify,out,part,base,g,look,plan) for g in groups]
            joined={key:val for f in futures for key,val in f.result().items()}
            if set(joined)!={k for k,r in look.items() if audit.at(r,'temporal') is not None}:
                raise ValueError('Lost or duplicated proposal')
            results[part]=joined
            print(part,len(joined),sum(x['registered'] for x in joined.values()),flush=True)
    pin=maps.seal(out/'raw.json',dict(plan=plan,results=results))
    print('sealed',pin,flush=True)
    evaluate(root,folder,results,batches,pin)


def evaluate(root,folder,results,batches,pin):
    rows=json.loads(maps.checked(folder/'audit.json',GALLERY))['rows']
    external=json.loads(maps.checked(root/'新时序盲样/manifest.json',transfer.ARCHIVE))
    report={}
    for rule in RULES:
        measured=[dict(r,reported=decide(r['base'],r['temporal'],
            results[r['part']].get(r['key'],{}).get('value'),rule)) for r in rows]
        ret=audit.measure(measured)
        transfer_scores=[]
        for g in external['groups']:
            counts={'frames':0,'locations':0,'unmarked_hints':0,'first':None}
            for item in g['rows']:
                key=item['photo_sha256']
                rec=batches['external'][key]
                box=decide(rec['base'],audit.at(rec,'temporal'),results['external'].get(key,{}).get('value'),rule)
                if item['boxes_xyxy']:
                    counts['frames']+=1
                    if box and max(iou(box,t) for t in item['boxes_xyxy'])>=.5:
                        counts['locations']+=1
                        if counts['first'] is None:
                            counts['first']=item['relative_seconds']
                elif box:
                    counts['unmarked_hints']+=1
            transfer_scores.append(dict(group=g['archive_group'],**counts))
        report[rule]=dict(reference=ret,transfer=transfer_scores)
        print(rule,*(ret[k] for k in ('early_hits','weak_hits','strict','early_no_prior','hits','prior','daily_hints','spans')))
    print('report',maps.seal(folder/'image_check/summary.json',dict(report=report,pin=pin)))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--workers',type=int,choices=range(1,9),default=4)
    args=parser.parse_args()
    run(args.root,args.folder,args.workers)
