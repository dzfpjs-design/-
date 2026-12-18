"""Compare pinned full-frame inference on camera views, without assigning real fire identities."""
from pathlib import Path
import argparse
import json
import os

import numpy as np
from scripts import fire_sensitive as d, fire_sensitive_replay as foreign, fire_pyrolabel as labels
from scripts import fire_crop_localization as metrics
from scripts.fire_onset_rank import iou

LEDGERS = '295dbe2956a943dc7acd2ce4ce21d33550f9bcd0c12af1e3e9b072d46ff3c6a4'
AUDIT = '6b7e245a077d4c82ce79083d2482d631235bf0310ae87fe7eef3842d94364463'
PREVIOUS = '64c21288a6dfa1d5c7130c9eea0e4442e5c3af1171a8f807c9934b5fae462de5'
LENS = '06f08e6388b89c9597525996d018482ebf3dd4154605163fb9de42432fef82de'


def marked(rows):
    selected = [r for r in rows if r['truth']]
    flagged = [r for r in selected if r['reported']]
    hit = [r for r in flagged if any(iou(r['reported'],box)>=.5 for box in r['truth'])]
    def count(items):
        return len({r['group'] for r in items})
    return dict(frames=len(selected),views=count(selected),triggered=count(flagged),located=count(hit),
                hit_frames=len(hit),empty=len(rows)-len(selected),
                empty_with_box=sum(not r['truth'] and bool(r['reported']) for r in rows))


def response(rows):
    spans = metrics.episodes(rows)
    flagged = [r['stamp'] for r in rows if r['reported']]
    return dict(frames=len(rows),triggered=len(flagged),episodes=len(spans),
                longest=max((r['end']-r['start'] for r in spans),default=None),times=flagged)


def summarize(rows):
    stats = metrics.assess(rows)
    early = [r for r in rows if r['truth'] and 0<=r['seconds']<=60]
    output = {k:stats[k] for k in ('views','hits','pre','prior','early_hits','early_views',
            'early_no_prior','daily','daily_hints','spans')}
    end = {k for k,v in stats['early_seconds'].items() if v<60}
    longer = {k for k in stats['prior_groups']}
    return dict(**output,strict=len(end),strict_no_prior=len(end-longer),
                first_minute=marked(early),weak=marked([r for r in early if r['weak']]))


def load_foreign(root):
    src = root/labels.FOLDER
    frames,truth,origin = [json.loads(d.maps.checked(src/(name+'.json'),pin)) for name,pin in
        [('inputs',labels.INPUTS),('labels',labels.LABELS),('provenance',labels.PROVENANCE)]]
    dest = root/d.HOME
    seal = (dest/'foreign-plan.json').read_bytes()
    spec = json.loads(seal)
    if (spec['inputs']!=labels.INPUTS or spec['models']!=dict(zip(foreign.METHODS,foreign.PINS,strict=True))
            or spec['threshold']!=d.THRESHOLD):
        raise ValueError('Different model or label set')
    predictions = json.loads((dest/'foreign.json').read_bytes())
    if predictions['plan']!=d.maps.digest(seal) or d.maps.digest(d.encode(predictions['rows']))!=predictions['check']:
        raise ValueError('Unsealed predictions')
    flagged = {r['group'] for r in origin if r['other_image_paths'] or r['pyro_sdis_split']}
    sections = {}
    for img,r,record,pred in zip(frames,truth,origin,predictions['rows'],strict=True):
        if (pred['key']!=img['digest'] or any(img[k]!=r[k] or img[k]!=record[k] for k in ('digest','group','stamp'))
                or (r['boxes'] and r['class_id']!=int(r['day'].startswith('2024')))):
            raise ValueError('Foreign frame identity changed')
        sets = [r['day'][:4],r['day'][:4]+'-'+r['split'],'identified' if r['group'] in flagged else 'unmatched']
        for name in foreign.METHODS:
            item = pred['outputs'][name]
            d.check([img],[item])
            row = dict(group=r['group'],truth=r['boxes'],reported=item['box'] if item['score']>=d.THRESHOLD else None)
            for subset in sets:
                sections.setdefault(subset,{}).setdefault(name,[]).append(row)
    return {k:{m:marked(items) for m,items in data.items()} for k,data in sections.items()}


def run(root):
    dest = root/d.HOME
    names = ['foreign-plan','foreign',*d.PARTS]
    pins = {k+'.json':d.maps.digest((dest/(k+'.json')).read_bytes()) for k in names}
    if d.maps.digest(json.dumps(pins,sort_keys=True).encode())!=LEDGERS:
        raise ValueError('Different model ledger')
    old = json.loads(d.maps.checked(root/'时序特征定位/audit.json',AUDIT))['rows']
    prior = json.loads(d.maps.checked(root/'季节值守/对照汇总.json',PREVIOUS))
    lens = json.loads(d.maps.checked(root/d.shift.HOME/'counts.json',LENS))['views']
    observed = {k:[] for k in ('base','sensitive','union')}
    seen, fixed, times = set(),{},[]
    for part in d.PARTS:
        src,frames = d.inputs(root,part)
        if any(f['digest'] in seen for f in frames):
            raise ValueError('Repeated evaluation image')
        seen.update(f['digest'] for f in frames)
        path = dest/part/'plan.json'
        plan = path.read_bytes()
        if json.loads(plan)!=d.plan(part,frames):
            raise ValueError('Source, runtime or model drift')
        predictions = d.load(dest/(part+'.json'),d.maps.digest(plan),frames)
        if part in d.maps.SOURCES:
            reference = [r for r in old if r['part']==part]
        else:
            rel = f'固定机位/双模型/{part}.json'
            reference = json.loads(d.maps.checked(root/'季节值守'/rel,prior['sources'][rel]))['rows']
        grouped = {k:[] for k in observed}
        for f,row,pred in zip(frames,reference,predictions,strict=True):
            if (row['key']!=f['digest'] or f['group']!=row.get('group',f['group']) or
                    f['stamp']!=row.get('stamp',f['stamp'])):
                raise ValueError('Unaligned exposure')
            times.append(pred['ms'])
            hint = pred['box'] if pred['score']>=d.THRESHOLD else None
            if pred['score']>=d.THRESHOLD and not hint:
                raise ValueError('Fired without localization')
            for mode,box in (('base',row['base']),('sensitive',hint),('union',row['base'] or hint)):
                grouped[mode].append(dict(row,group=f['group'],stamp=f['stamp'],reported=box))
        if part in d.maps.SOURCES:
            for key in observed:
                observed[key].extend(grouped[key])
        else:
            fixed[part] = {k:response(rows) for k,rows in grouped.items()}
            if fixed[part]['base']['times']!=lens[part]['base']['timestamps']:
                raise ValueError('Different reference exposures')
    return dict(ledgers=pins,archive={k:summarize(v) for k,v in observed.items()},fixed=fixed,
                foreign=load_foreign(root),frames=len(times),model_latency_ms=np.percentile(times,[50,95]).tolist())


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    root = parser.parse_args().root.resolve()
    report = run(root)
    print(d.maps.seal(root/d.HOME/'summary.json',report))
