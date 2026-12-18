"""Measure the existing queue and supplementary cues without replacing any alarm or annotation."""
import argparse
from collections import Counter
from pathlib import Path
import os

import numpy as np

from scripts import fire_canopy_policy as policy, fire_auxiliary_score as archive
from scripts.fire_crop_localization import episodes
from scripts.fire_onset import read, require, fingerprint, serialize


net=policy.net
CALIBRATION='061d9ce92b5f6faab962f1edb8451af3a448eee28ba0c3930013dc062eb9c18e'
MODELS=('raccoon','quokka')
PINS={
    'raccoon':dict(zip(net.EVENTS,(
        '8d68acb634426ecb4b5b4cf6a104b4d0c4c3711d818d8e20b5df85d785e6165f',
        '970dfa38ef2d3ff405f9ba55373919e396ef4f61f82580e113e8d0a03196040c',
        '0b2bc490c333288291471b4059ff72752a3bc5a11766ffa8b8b567074e00ba30'),strict=True)),
    'quokka':dict(zip(net.EVENTS,(
        'a68dd95cc05e80c3f94657cd8eac55f2447b3ffa22eb590382e9889ead744f76',
        'f2a04e7a3171e9bdaf596f876a55b8a97bdce8fba9d79820800780bb84686e72',
        '9985710ce563b4469eed456355193b9f4db49f1eecdbadf8921b1de32c72d48e'),strict=True))}
METHODS=dict(raccoon=policy.METHODS,quokka=('fixed','weak','rise'))


def settings(root):
    source=read(root/net.HOME/'calibration.json',CALIBRATION)
    require(source['software']==fingerprint(Path(policy.__file__).read_bytes()),'Changed temporal scoring')
    return source['cut']


def compare(rows,signals):
    """An additional review location is eligible only when the original queue has none."""
    x=archive.measure(rows,'base')
    baseline={g:t for g,t in x['first'].items()}
    result={}
    for mode in ['base','auxiliary',*signals]:
        inputs=[]
        for r in rows:
            new=None if mode=='base' else r['cue'] if mode=='auxiliary' else signals[mode][r['key']]
            inputs.append(dict(r,cue=new))
        item=archive.measure(inputs,'combined')
        item['gains']={g:t for g,t in item['first'].items() if g not in baseline or t<baseline[g]}
        if mode not in ('base','auxiliary'):
            item['alone']=archive.measure(inputs,'cue')
        result[mode]=item
    return result


def burden(rows,signals):
    out={}
    for name in ['base','auxiliary',*signals]:
        data=[]
        for r in rows:
            added=None if name=='base' else r['cue'] if name=='auxiliary' else signals[name][r['key']]
            data.append(dict(r,reported=r['base'] or added))
        intervals=episodes(data)
        out[name]=dict(frames=sum(bool(r['reported']) for r in data),episodes=len(intervals),
                       added=sum(not x['had_base'] for x in intervals),
                       new_by_part=dict(Counter(r['part'] for r in data if not r['base'] and r['reported'])))
    return out


def signals_for(root,rows,pins,cut):
    outputs={}
    runtime={}
    for model,parts in pins.items():
        images=[r for part,pin in parts.items() for r in policy.load(root,model,part,pin)]
        scores=policy.stream(images)
        for r,x in zip(rows,images,strict=True):
            require((r['key'],r['group'],r['stamp'])==(x['digest'],x['group'],x['stamp']),'Wrong exposure')
        runtime[model]=np.percentile([r['ms'] for r in images],[50,95]).tolist()
        for mode in METHODS[model]:
            outputs[model+'_'+mode]={k:policy.decisions(v,cut)[mode] for k,v in scores.items()}
    return outputs,runtime


def run(root,control=None):
    cut=settings(root)
    fires,background=archive.join(root)
    pins=PINS if control is None else control
    rows=fires if control is None else background
    if control is not None:
        require(all(list(s)==list(net.CONTROL) for s in pins.values()),'Missing control day')
    output,timing=signals_for(root,rows,pins,cut)
    result=(compare if control is None else burden)(rows,output)
    name='fires' if control is None else 'background-'+'-'.join(pins)
    pin=net.clips.maps.seal(root/net.HOME/(name+'.json'),dict(calibration=CALIBRATION,
        code=fingerprint(Path(__file__).read_bytes()),source=archive.FRAMES,inputs=pins,
        result=result,timing=timing,count=len(rows)))
    for k,v in result.items():
        if control is None:
            print(k,len(v['early']),v['strict'],len(v['first']),v['prior'],v['correct'])
        else:
            print(k,v['frames'],v['episodes'],v['added'])
    print(pin)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('--controls',nargs=2,metavar=('file','sha'))
    args=parser.parse_args()
    os.umask(0o077)
    controls=None
    if args.controls:
        ids=read(Path(args.controls[0]),args.controls[1])
        controls={k:{p:entry[p] for p in net.CONTROL} for k,entry in ids.items()}
    run(args.root.resolve(),controls)
