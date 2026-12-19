"""Seal candidate choices before scoring. Reuse the same thresholds as the whole-frame control."""
import argparse
import json
from pathlib import Path

from scripts import fire_camera_band as band
from scripts.fire_bench import checksum
from scripts.fire_codec_train import earliest
from scripts.fire_native_coverage import burden, covered, geometry, select, summarize
from scripts.fire_prior_cues import require
from scripts.fire_ridge_proposals import BASE,checked,datasets,seal,source

INDEX = '608114c8ca0dcd45d0ed0e9064b87409689e44abec1db5533011d533eb4794ca'


def predictions(dest,part,items):
    folder = dest/'bands'
    pins = json.loads(checked(folder/'index.json',INDEX))
    info = json.loads(checked(folder/part/'index.json',pins[part]))
    config = json.loads(checked(folder/'config.json',info['config']))
    require(config['source']==checksum(Path(band.__file__).read_bytes()) and config['inputs']==band.PINS)
    for block,batch in band.blocks(items):
        data = band.restore_part(info['blocks'][block],info['config'],folder/part,block,batch)
        for pair in data:
            yield {mode:b[None] for mode,b in zip(band.ARMS,pair,strict=True)}


def choose(root,encoded,dest):
    rows = {}
    for name,(_,items) in datasets(root,encoded).items():
        if name not in band.PINS:
            continue
        rows[name] = [dict(watch=row['watch'],choices={mode:select(arr) for mode,arr in raw.items()})
                      for row,raw in zip(items,predictions(dest,name,items),strict=True)]
    return seal(dest/'candidates.json',dict(rows=rows,index=INDEX,script=checksum(Path(__file__).read_bytes())))


def inside(size,box):
    w,h = size
    return any(x<=box[0]*w and box[2]*w<=x+width and y+.02*height<=box[1]*h and
               box[3]*h<=y+.98*height for x,y,width,height in band.rectangles(h,w))


def assess(root,encoded,dest,pin):
    data = json.loads(checked(dest/'candidates.json',pin))
    require(data['index']==INDEX and data['script']==checksum(Path(__file__).read_bytes()))
    truth = source(root)
    original = json.loads(checked(encoded/'baseline.json',BASE))
    annotated,prior,days = [],[],[]
    result = dict(pin=pin,base=BASE)
    for part,(_,items) in datasets(root,encoded).items():
        if part not in band.PINS:
            continue
        labels = truth.get(part,[None]*len(items))
        baseline = original['scores'].get(part,[None]*len(items))
        starts = earliest(labels) if part!='days' else {}
        for row,pred,raw,t,b in zip(items,data['rows'][part],predictions(dest,part,items),labels,baseline,strict=True):
            require(pred['watch']==row['watch'] and (b is None or b['watch']==row['watch']))
            available = b is None or (b['good'] and not any(b[k] for k in ('cue','alarm','follow')))
            record = dict(group=row['group'],stamp=row['stamp'],available=available,weak=bool(b and b['weak']),**pred)
            if t is None:
                days.append(record)
                continue
            require(t['digest']==row['digest'] and t['stamp']==row['stamp'])
            if t['box'] and t.get('box_status','annotated')=='annotated':
                possible = {k:geometry(v,t['box']) for k,v in raw.items()}
                annotated.append(dict(record,box=t['box'],t=t['t'],inside=inside(t['size'],t['box']),possible=possible))
            elif part=='timeline' and t['box_status']=='pre_onset' and t['stamp']<=starts[t['event']]-300:
                prior.append(record)
        if part=='valid':
            result['valid'] = summarize(annotated,band.ARMS)
            annotated = []
    require((len(annotated),len(prior),len(days))==(226,638,2880))
    for tag,rows in (('all',annotated),('early',[r for r in annotated if 0<=r['t']<60]),
                     ('minute',[r for r in annotated if 0<=r['t']<=60])):
        summary = summarize(rows,band.ARMS)
        summary['inside'] = sum(r['inside'] for r in rows)
        for mode in band.ARMS:
            summary['views'][mode]['only_here'] = sum(
                r['possible'][mode]['full'] and not r['possible'][next(k for k in band.ARMS if k!=mode)]['full']
                for r in rows)
            for rule in ('strong','paired'):
                summary['views'][mode][rule]['located'] = [r['watch'] for r in rows if r['available']
                                                         and covered(r['choices'][mode][rule],r['box'])]
        result[tag] = summary
    for tag,rows in (('prior',prior),('days',days)):
        result[tag] = {k:{rule:burden([r for r in rows if r['available'] and r['choices'][k][rule]])
                          for rule in ('strong','paired')} for k in band.ARMS}
    return seal(dest/'coverage.json',result)


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for k in ('root','encoded','dest'):
        p.add_argument(k,type=Path)
    p.add_argument('--candidates')
    a = p.parse_args()
    if a.candidates:
        print(assess(a.root,a.encoded,a.dest,a.candidates))
    else:
        print(choose(a.root,a.encoded,a.dest))
