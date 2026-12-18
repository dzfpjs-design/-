"""Past-only position history, calibrated on development cameras before opening fire results."""
import argparse
from collections import deque
from math import sqrt
import os
from pathlib import Path

from scripts import fire_canopy as net
from scripts.fire_onset import read, fingerprint, serialize, require


PINS = dict(train='664785e38300b6a0772396e15e654936c0e8c5aa3412ac797a16954e41dcef75',
            valid='8cee3122bd15ca92c67ab681ae83dbcb9647effd1c1e0743aec575ffaa7fb970',
            ridge='ab1729bacb8b1bb32e3d53e39f3d89a29f5a240a6020f011a96e33ba9a801493')
METHODS=('fixed','weak','rise','sparse','strict')


def history(current,prior):
    """Compare the recent 10–90 s with older samples at the same location.
    A single frame without sufficient background cannot qualify for this supplement.
    """
    before=[(current['stamp']-p['stamp'],p['boxes']) for p in prior]
    old=[(age,boxes) for age,boxes in before if 90<age<=720]
    if len(old)<3 or old[0][0]-old[-1][0]<100:
        return 0.,None
    short=[boxes for age,boxes in before if 10<=age<=90]
    best=0.,None
    for p,b in current['boxes']:
        if p<.01 or (b[2]-b[0])*(b[3]-b[1])>=.15:
            continue
        def support(boxes):
            return max((q for q,a in boxes if net.overlap(a,b)>=.2),default=0.)
        # A single previously overlapping cloud is insufficient to establish a
        # recurring object. Keep the second strongest historical response.
        background=sorted((support(boxes) for _,boxes in old),reverse=True)[1]
        recent=max(map(support,short),default=0.)
        value=(p+.6*sqrt(p*min(p,recent)))/(1+12*background)
        if value>best[0]:
            best=value,b
    return best


def stream(rows):
    out={}
    for group in net.clips.source.partition(rows):
        past=deque()
        for r in group:
            if past and (r['size']!=past[-1]['size'] or r['stamp']-past[-1]['stamp']>150):
                past.clear()
            while past and r['stamp']-past[0]['stamp']>720:
                past.popleft()
            raw=r['boxes'][0] if r['boxes'] else [0.,None]
            out[r['digest']]=dict(raw=raw,rise=history(r,past))
            past.append(r)
    return out


def decisions(record,cut):
    p,b=record['raw']
    q,a=record['rise']
    return dict(fixed=b if p>=.5 else None,weak=b if p>=.05 else None,
                rise=a if q>=.05 else None,sparse=b if p>cut['raw'] else None,
                strict=a if q>cut['rise'] else None)


def load(root,name,part,pin):
    path=root/net.HOME/name/part
    src=net.clips.dataset(root,part)[1]
    index=read(path/'index.json',pin)
    require(index['plan']==fingerprint(serialize(net.specification(name,part,src))),'Changed detector or input')
    read(path/'plan.json',index['plan'])
    rows=[]
    for i,p in enumerate(index['blocks']):
        chunk=read(path/f'{i:04d}.json',p)
        require(chunk['plan']==index['plan'],'Mixed inference')
        rows.extend(chunk['rows'])
    net.check(rows,src)
    return [dict(s,boxes=x['boxes'],ms=x['ms']) for s,x in zip(src,rows,strict=True)]


def disjoint(root):
    used=[]
    summary=[]
    for parts in (('train',),('valid',),('ridge',),net.EVENTS,net.CONTROL):
        sources=[r for p in parts for r in net.clips.dataset(root,p)[1]]
        frames={r['digest'] for r in sources}
        days={r['group'][:8] for r in sources}
        stamps={(r['group'].rsplit('_',1)[-1],r['stamp']) for r in sources}
        require(len(frames)==len(sources),'Duplicates')
        for a,b,c in used:
            require(not (frames&a or days&b or stamps&c),'Contaminated evaluation')
        used.append((frames,days,stamps))
        summary.append([len(frames),len(days)])
    return summary


def threshold(samples):
    # Research comparison with a common maximum of one development cue per
    # 1,440 sampled frames. This is not a camera-day false alarm rate.
    cap=len(samples)//1440
    return {key:max(.01,sorted([s[key][0] for s in samples],reverse=True)[cap]) for key in ('raw','rise')}


def eligible(labels):
    # Same-day start across all views, as in fire_rise_train. This reader
    # also works in the standalone ONNX environment without PyTorch.
    first={}
    for r in labels:
        day=r['event']
        first[day]=min(first.get(day,float('inf')),r['stamp']-r['t'])
    return {r['digest'] for r in labels if (r['t']>=0 and r.get('box')) or
            (not r.get('box') and r['stamp']<=first[r['event']]-300)}


def calibrate(root):
    counts=disjoint(root)
    controls=[]
    samples={}
    for part,pin in PINS.items():
        rows=load(root,'raccoon',part,pin)
        scores=stream(rows)
        labels=[] if part=='ridge' else net.clips.maps.manifest(root,part,True)
        truth={r['digest']:r for r in labels}
        keep=eligible(labels) if labels else scores
        samples[part]=[]
        for r in rows:
            k=r['digest']
            if k not in keep:
                continue
            label=truth.get(k,{})
            if not label.get('box'):
                controls.append(scores[k])
            samples[part].append((scores[k],label))
    cut=threshold(controls)
    result={}
    for part,items in samples.items():
        stats={}
        for method in METHODS:
            pre=hits=early=0
            for pair,label in items:
                box=decisions(pair,cut)[method]
                if not box:
                    continue
                if not label.get('box'):
                    pre+=1
                elif net.overlap(box,label['box'])>=.5:
                    hits+=1
                    early+=int(0<=label['t']<=60)
            stats[method]=[pre,early,hits]
        result[part]=stats
    return dict(files=PINS,controls=len(controls),cut=cut,counts=counts,stats=result,
                software=fingerprint(Path(__file__).read_bytes()))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    args=parser.parse_args()
    os.umask(0o077)
    folder=args.root.resolve()
    result=calibrate(folder)
    print(result['counts'],result['cut'],result['stats'])
    print(net.clips.maps.seal(folder/net.HOME/'calibration.json',result))
