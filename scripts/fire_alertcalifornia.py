"""Isolated research only. Source credit ALERTCalifornia | UC San Diego, PG&E and CAL FIRE."""
import argparse
from collections import Counter
from datetime import datetime,timedelta,timezone
from functools import lru_cache
import os
from pathlib import Path

from scripts import fire_motion_frames as clips
from scripts.fire_onset import read,require,fingerprint
from scripts.fire_bench import PRIMARY,SECONDARY
from scripts.fire_peak_transfer import FROZEN
from scripts.fire_onset_rank import iou
from generic_agents.fire_watch_focus import auxiliary

HOME='加州火场首烟'
SOURCE='eac51159d16f6d580d28c71fdf8301052af6b641e216de2d8258d5612b79fb8d'
SCENES=('coyote','pickett')


def keyframe(row):
    """Use the camera's centiseconds. Playback position in a compilation is irrelevant."""
    clock=datetime.strptime(row['clock'],'%H:%M:%S.%f')
    number=((clock.hour*60+clock.minute)*60+clock.second)*100+clock.microsecond//10000
    require(number/100==row['stamp'] and clock.microsecond%10000==0,'Different clock')
    return number


def history(seq,index):
    ids=[index]
    for j in range(index-1,-1,-1):
        if seq[j]['group']!=seq[index]['group'] or seq[j]['size']!=seq[index]['size']:
            return []
        gap=seq[ids[-1]]['tick']-seq[j]['tick']
        if gap>15000 or seq[index]['tick']-seq[j]['tick']>48000:
            return []
        if gap>=3000:
            ids.append(j)
        if len(ids)==6:
            return ids[::-1]
    return []


def prepare(root):
    import cv2
    data=read(root/'alert-source.json',SOURCE)
    photos=[]
    seen=set()
    for name in SCENES:
        source=data['events'][name]
        movie=root/source['file']
        require(movie.stat().st_size==source['bytes'] and clips.source.file_sha(movie)==source['sha256'],
                'Video changed')
        selected=source['frames']
        require(selected[-1]['pose']=='exclude_pan' and selected[-1]['frame']==source['first_pan_frame']
                and all(s['pose']=='prior' for s in selected[:-1]),'Unrecognized camera switch')
        cap=cv2.VideoCapture(str(movie))
        position=-1
        try:
            for s in selected:
                tick=keyframe(s)
                require(position<s['frame'] and s['digest'] not in seen,'Repeated source')
                seen.add(s['digest'])
                while position<s['frame']:
                    require(cap.grab(),'Short movie')
                    position+=1
                ok,pixels=cap.retrieve()
                raw=clips.maps.checked(root/s['file'],s['digest'])
                import numpy as np
                require(ok and list(pixels.shape[1::-1])==s['size'] and
                        np.array_equal(pixels,cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)),
                        'Source pixel mismatch')
                if s['pose']=='prior':
                    photos.append(dict(group=name,tick=tick,frame=position,size=s['size'],file=s['file'],
                                       digest=s['digest'],stamp=s['stamp']))
        finally:
            cap.release()
    require(len(photos)==85 and len(clips.source.partition(photos))==2,'Incomplete input')
    inputs=clips.maps.seal(root/'inputs.json',photos)
    code=fingerprint(Path(__file__).read_bytes())
    protocol=dict(inputs=inputs,source=SOURCE,software=code,networks=[PRIMARY,SECONDARY,FROZEN],
                  confidence=.5,iou=.5,max_area=.15,first_seconds=60,uncertain_edge_seconds=1,
                  history='six most recent separated by 30..150 seconds over at most 480 seconds')
    return clips.maps.seal(root/'protocol.json',protocol)


def detector(seq,root):
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_visibility import inspect_frames
    pair=load_detector('cpu')
    require([pair.primary.digest,pair.secondary.digest]==[PRIMARY,SECONDARY],'Changed weights')
    records=[]
    for s in seq:
        t=datetime(2000,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=10*s['tick'])
        raw=clips.maps.checked(root/s['file'],s['digest'])
        result=pair.analyze(raw,captured_at=t,scope_id='archive',source_id=s['group'],view_id=s['group'])
        inspect_frames([result],[(t,raw)])
        require(result['secondary_score'] is not None,'Lost detector')
        extra=None
        if result['category']=='weak' and result['visibility']=='detail':
            extra=auxiliary(result['secondary_score'],result['secondary_box'],.5)
        records.append(dict(key=s['digest'],alarm=result['alarm'],base=result['follow_up_box'],
                       primary=result['smoke_probability'],secondary=result['secondary_score'],
                       primary_box=result['box'],secondary_box=result['secondary_box'],extra=extra,
                       visibility=result['visibility']))
    return records


def temporal(root,groups):
    from scripts import fire_peak_eval as scoring
    from scripts.fire_peak_eval import peaks,torch
    require(scoring.SELECTED==FROZEN,'Temporal recipe changed')
    policy,models=scoring.frozen(root.parent,'mps')
    net,_=peaks.fit.load(root.parent,'mps')
    prior=set()
    for split in peaks.PARTS:
        images,_=clips.read(root.parent,split)
        prior.update(x['digest'] for x in images)
    scores=[]
    for seq in groups:
        require(all(s['digest'] not in prior for s in seq),'Repeated image')
        @lru_cache(maxsize=64)
        def image(i):
            return clips.source.image(root,seq[i])
        for start in range(0,len(seq),12):
            window=seq[start:start+12]
            paths=[history(seq,i) for i in range(start,start+len(window))]
            inputs=[clips.encode([image(i) for i in indices]) if indices else None for indices in paths]
            batch=[dict(key=s['digest'],state='ok' if x is not None else 'unstable' if w else 'history')
                   for s,x,w in zip(window,inputs,paths,strict=True)]
            with torch.inference_mode():
                found=peaks.generate(root/'patches',batch,inputs,net,'mps')
                chips=[peaks.decode(root/'patches',p) for p in found if p['peaks']]
                output=scoring.run_batch(found,chips,policy,models,'mps')
            for entry,indices in zip(output,paths,strict=True):
                entry['history']=[seq[i]['digest'] for i in indices[:-1]]
            scores.extend(output)
    return scores


def compare(rows,spec,base,extra):
    index={s['frame']:s['tick'] for s in rows}
    first=index[spec['first_candidate']]
    last=index[spec['last_no_distinct_plume']]
    require(last<first and index[spec['last_candidate_plus_60s']]<=first+6000
            <index[spec['next_after_60s']],'Invalid source interval')
    labels={}
    for n,area in enumerate(spec['areas']):
        for i in area['frames']:
            require(i in index and i not in labels,'Missing or duplicate mark')
            labels[i]=(n,[a/b for a,b in zip(area['xyxy'],(640,360,640,360),strict=True)])
    result=[]
    for s,d,p in zip(rows,base,extra,strict=True):
        require(s['digest']==d['key']==p['key'] and s['size']==[640,360],'Mismatched image')
        dt=s['tick']-first
        signal={'alarm':d['base'] if d['alarm'] else None,'base':d['base'],'focus':d['base'] or d['extra']}
        for name in ('motion','patch','isolation','joint'):
            v=p['decisions'].get(name)
            signal[name]=d['base'] or (v['adjusted'] if v and v['send'] else None)
        mark=labels.get(s['frame'])
        out=dict(frame=s['frame'],delta=dt/100,edge=abs(dt-6000)<=100,state=p['state'],
                 triggered=[k for k,b in signal.items() if b])
        if mark:
            n,truth=mark
            out.update(area=n,overlap={k:iou(box,truth) for k,box in signal.items() if box},
                       centered=[k for k,box in signal.items() if box and
                                 truth[0]<=(box[0]+box[2])/2<=truth[2] and
                                 truth[1]<=(box[1]+box[3])/2<=truth[3]])
        result.append(out)
    return dict(pre_gap=(first-last)/100,first_frames=sum(0<=r['delta']<=60 for r in result),
                states=dict(Counter(r['state'] for r in result)),rows=result)


def run(base,mode,pin):
    root=base/HOME
    if mode=='prepare':
        return prepare(root)
    require(pin and len(pin)==64,'Need the original protocol checksum')
    plan=read(root/'protocol.json',pin)
    require(plan['software']==fingerprint(Path(__file__).read_bytes()),'New implementation')
    images=read(root/'inputs.json',plan['inputs'])
    groups=clips.source.partition(images)
    if mode=='detector':
        return clips.maps.seal(root/'detector.json',dict(plan=pin,rows=[d for g in groups for d in detector(g,root)]))
    if mode=='temporal':
        return clips.maps.seal(root/'temporal.json',dict(plan=pin,rows=temporal(root,groups)))
    d,t=[read(root/(s+'.json')) for s in ('detector','temporal')]
    require(d['plan']==t['plan']==pin and len(d['rows'])==len(t['rows'])==len(images),'Incomplete replay')
    source=read(root/'alert-source.json',SOURCE)
    summary={}
    k=0
    for seq in groups:
        n=k+len(seq)
        name=seq[0]['group']
        for i,v in enumerate(t['rows'][k:n]):
            require(v['history']==[seq[j]['digest'] for j in history(seq,i)[:-1]],'Future or foreign history')
        summary[name]=compare(seq,source['events'][name],d['rows'][k:n],t['rows'][k:n])
        k=n
    return clips.maps.seal(root/'comparison.json',dict(protocol=pin,detector=clips.source.file_sha(root/'detector.json'),
           temporal=clips.source.file_sha(root/'temporal.json'),scenes=summary))


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('mode',choices=('prepare','detector','temporal','compare'))
    cli.add_argument('--pin')
    args=cli.parse_args()
    print(run(args.root.resolve(),args.mode,args.pin))
