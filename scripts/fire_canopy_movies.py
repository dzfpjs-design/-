"""Fixed-pose footage. Credit ALERTCalifornia | UC San Diego, PG&E and CAL FIRE."""
import argparse
from pathlib import Path
import os

import cv2
import numpy as np

from scripts import fire_alertcalifornia as previous
from scripts.fire_onset import fingerprint, require, read

HOME='加州火场对照'
SOURCE='83737139b6fa152d5e357fe59d6890f644bd2568fe09c39a9a76b3e74d433ba6'
SCENES=('crystal','cow')
clips=previous.clips


def code():
    return [clips.source.file_sha(Path(__file__).with_name(n+'.py')) for n in (
        'fire_canopy_movies','fire_alertcalifornia','fire_canopy','fire_canopy_policy','fire_canopy_score')]


def prepare(root):
    from scripts import fire_canopy_score as scoring
    data=read(root/'alert-source.json',SOURCE)
    photos=[]
    for name in SCENES:
        source=data['events'][name]
        movie=root/source['file']
        require(movie.stat().st_size==source['bytes'] and clips.source.file_sha(movie)==source['sha256'],
                'Changed original recording')
        items=source['frames']
        pan=source['first_pan_frame']
        require(items[-1]['pose']=='exclude_pan' and items[-1]['frame']>=pan and
                source['last_same_pose_frame']<pan and all(s['pose']=='prior' and
                s['frame']<=source['last_same_pose_frame'] for s in items[:-1]),'Changed pose')
        cap=cv2.VideoCapture(str(movie))
        j=-1
        try:
            for s in items:
                tick=previous.keyframe(s)
                require(j<s['frame'],'Reordered frame')
                while j<s['frame']:
                    require(cap.grab(),'Missing frame')
                    j+=1
                ok,im=cap.retrieve()
                blob=clips.maps.checked(root/s['file'],s['digest'])
                require(ok and s['size']==list(im.shape[1::-1])==[640,360] and
                        np.array_equal(im,cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR)),
                        'Pixels differ from source video')
                if s['pose']=='prior':
                    photos.append(dict(group=name,digest=s['digest'],frame=j,file=s['file'],
                                       tick=tick,stamp=s['stamp'],size=s['size']))
        finally:
            cap.release()
    require([len(g) for g in clips.source.partition(photos)]==[29,20],'Wrong scene lengths')
    known={s['digest'] for part in (*scoring.net.EVENTS,*scoring.net.DEVELOP,*scoring.net.CONTROL)
           for s in clips.dataset(root.parent,part)[1]}
    require(not any(r['digest'] in known for r in photos),'Repeated image')
    sig=clips.maps.seal(root/'inputs.json',photos)
    return clips.maps.seal(root/'protocol.json',dict(inputs=sig,source=SOURCE,code=code(),
        calibration=scoring.CALIBRATION,cut=scoring.settings(root.parent),
        rules=scoring.METHODS,models=scoring.net.MODELS,base=[previous.PRIMARY,previous.SECONDARY,previous.FROZEN],
        hit_iou=.5,seconds=60,edge_seconds=1,clock='camera_centiseconds'))


def trial(root,mode,rows):
    if mode=='detector':
        return [s for g in clips.source.partition(rows) for s in previous.detector(g,root)]
    if mode=='temporal':
        return previous.temporal(root,clips.source.partition(rows))
    from scripts import fire_canopy_score as scoring
    model=scoring.net.load(root.parent/scoring.net.HOME/'权重',mode)
    outputs=[]
    for s in rows:
        image=scoring.net.images.image(root,s)
        outputs.append(dict(s,boxes=scoring.net.detect(model,image)))
    return outputs


def assess(root,pin,plan,photos):
    from scripts import fire_canopy_score as scoring
    files={}
    items={}
    for mode in ('detector','temporal',*scoring.MODELS):
        path=root/(mode+'.json')
        files[mode]=clips.source.file_sha(path)
        source=read(path,files[mode])
        require(source['plan']==pin and len(source['rows'])==len(photos),'Incomplete movie scoring')
        items[mode]=source['rows']
    outputs={}
    for model in scoring.MODELS:
        require(all({k:s[k] for k in frame}==frame for frame,s in zip(photos,items[model],strict=True)),
                'Changed camera history')
        values=scoring.policy.stream(items[model])
        for method in scoring.METHODS[model]:
            outputs[model+'_'+method]={k:scoring.policy.decisions(v,plan['cut'])[method] for k,v in values.items()}
    source=read(root/'alert-source.json',SOURCE)
    scenes={}
    start=0
    for group in clips.source.partition(photos):
        name=group[0]['group']
        spec=source['events'][name]
        end=start+len(group)
        temporal=items['temporal'][start:end]
        for i,t in enumerate(temporal):
            require(t['history']==[s['digest'] for s in (group[j] for j in previous.history(group,i)[:-1])],
                    'Incorrect temporal history')
        result=previous.compare(group,spec,items['detector'][start:end],temporal)
        for s,record in zip(group,result['rows'],strict=True):
            for method,by_key in outputs.items():
                box=by_key[s['digest']]
                if not box:
                    continue
                record['triggered'].append(method)
                if 'area' not in record:
                    continue
                mark=spec['areas'][record['area']]['xyxy']
                x,y,u,v=truth=[c/n for c,n in zip(mark,[640,360,640,360],strict=True)]
                record['overlap'][method]=previous.iou(box,truth)
                if x<=(box[0]+box[2])/2<=u and y<=(box[1]+box[3])/2<=v:
                    record['centered'].append(method)
        scenes[name]=result
        start=end
    return clips.maps.seal(root/'comparison.json',dict(plan=pin,files=files,scenes=scenes))


def run(root,mode,pin):
    if mode=='prepare':
        return prepare(root)
    require(pin and len(pin)==64,'Need the frozen protocol')
    plan=read(root/'protocol.json',pin)
    require(code()==plan['code'] and plan['source']==SOURCE,'Changed protocol')
    photos=read(root/'inputs.json',plan['inputs'])
    if mode=='score':
        return assess(root,pin,plan,photos)
    return clips.maps.seal(root/(mode+'.json'),dict(plan=pin,rows=trial(root,mode,photos)))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('mode',choices=['prepare','detector','temporal','raccoon','quokka','score'])
    parser.add_argument('pin',nargs='?')
    args=parser.parse_args()
    os.umask(0o077)
    print(run(args.root.resolve()/HOME,args.mode,args.pin))
