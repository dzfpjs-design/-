"""Compare timing with the existing same-frame spatial annotations, never label a missing box clear."""
from math import isfinite
import os
from pathlib import Path
import sys

from scripts import fire_cite_spatial as spatial
from scripts.fire_cite_archive import check
from scripts.fire_cite_score import infer, packet, decisions, validate_sources, RUN
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

LABELS='609013d35a150b130ba6e62f1434c5a60a39f4573c86698f36c5721a955ee7d8'


def annotation(raw):
    row=raw.decode('ascii').split()
    check(len(row)==5 and row[0]=='0','Unexpected class or count')
    x,y,w,h=map(float,row[1:])
    a,b,c,d=x-w/2,y-h/2,x+w/2,y+h/2
    check(all(isfinite(v) for v in (a,b,c,d)) and -.000001<=a<c<=1.000001 and
          -.000001<=b<d<=1.000001,'Invalid rectangle')
    return [max(0.,a),max(0.,b),min(1.,c),min(1.,d)]


def locate(vote,box,ref):
    if not vote or not ref or not box:
        return None
    overlap=iou(box,ref)
    return dict(iou=overlap,aligned=overlap>=.50)


def summary(records):
    known=[r for r in records if r['R']['ref'] is not None]
    missing=[r for r in known if r['L']['ref'] is None]
    def table(group):
        out={}
        for arm in spatial.ARMS:
            fires=[r for r in group if r['R']['detectors'][arm]['hit']]
            timely=[r for r in fires if r['clean'][arm]]
            def count(rows):
                flags=[r['R']['detectors'][arm]['match'] for r in rows]
                return sum(v is not None and v['aligned'] for v in flags)
            out[arm]=dict(signals=len(fires),aligned=count(fires),clean=len(timely),aligned_clean=count(timely),
                          missing_boxes=sum(r['R']['detectors'][arm]['match'] is None for r in fires))
        return out
    return dict(total=len(records),reference=len(known),disagreement=sum(r['L']['ref'] is not None for r in records),
                with_prior_box=len(known)-len(missing),no_prior_box=len(missing),
                at_reference=table(known),no_prior_box_summary=table(missing))


def run(root,folder,out):
    from scripts import fire_bench
    refs=verified_json(out/'annotations.json',LABELS)
    check(refs['summary']==spatial.SUMMARY and refs['archive']==spatial.source.CENTRAL_SHA,'Moved labels')
    targets=spatial.paired(folder)
    _,images,_=validate_sources(folder)
    idx=verified_json(folder/'replay/index.json',spatial.INDEX)
    recipe=verified_json(folder/'replay/plan.json',RUN)
    check(recipe['recipe']['thresholds'][1]==fire_bench.THRESHOLD and idx['run']==RUN,'Threshold drift')
    infer.init(root)
    report={}
    cache={}
    for label,target in targets.items():
        key=target['key']
        if key not in cache:
            cache[key]=packet(folder/'replay',key,images[key],RUN,idx['views'][key])
        row=cache[key][target['index']]
        ref=None
        if label in refs['entries']:
            item=refs['entries'][label]
            check(item['file']==digest(label.encode())+'.txt','Moved label')
            raw=(out/item['file']).read_bytes()
            check(digest(raw)==item['sha256'],'Changed geometry')
            ref=annotation(raw)
        image=target['image']
        data=(folder/'frames'/image['file']).read_bytes()
        check(digest(data)==row['sha256']==image['sha256'],'Changed camera bytes')
        # The secondary box was not stored by the first timing pass. Reproduce its exact frozen score.
        secondary,box=infer.detector.secondary(fire_bench._decode(data))
        check(secondary==row['temporal']['secondary'],'Secondary detector changed')
        votes=decisions(row,fire_bench.THRESHOLD)
        detectors={}
        for method in spatial.ARMS:
            geometry=box if method=='yolov8s' else (row[method] or {}).get('box')
            hit=votes[method]
            detectors[method]=dict(hit=hit,box=list(geometry) if hit and geometry else None,
                                   match=locate(hit,geometry,ref))
        clean={m:target['record']['methods'][m]['clean_L60'] for m in spatial.ARMS}
        view=report.setdefault(key,dict(clean=clean))
        view[target['side']]=dict(ref=ref,file=image['file'],detectors=detectors)
    check(len(report)==59 and all(set(v)=={'clean','L','R'} for v in report.values()),'Incomplete pairs')
    totals=summary(list(report.values()))
    check((totals['reference'],totals['disagreement'])==(56,42),'Changed archive coverage')
    publish(out/'localization.json',dict(acceptance=False,field_evidence=False,annotations=LABELS,
            prediction=spatial.INDEX,summary=spatial.SUMMARY,iou=.50,records=report,totals=totals))
    print(digest((out/'localization.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:]))
