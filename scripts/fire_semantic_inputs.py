"""Build a private, development-only replay. Never load sealed evaluation images."""
from fractions import Fraction
from hashlib import sha256
from math import ceil
from pathlib import Path
import argparse
import json
import os

from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_alert_video import checked
from scripts import fire_fesb as fesb

FESB = {'Smoke3':'f9c429ef6483d5ea1fd6245566793f5a80db4777fb8770589c7fd427a2ec1e01',
        'Smoke4':'6f3f781524c8d1f7d52756aa9f5d9111a95a3897dc2aca46920b8e5dd19644f4',
        'Smoke5':'7bf19e6ce2b7689b677c6177fa5f68d07f1d2d36334dc09c9dec1a0e10bbe91f',
        'NoSmoke1':'8531bf8b44512906d9965fc5e24e0f90382e4bca66b2d88d6cffbe3c38825350'}
DAYS = 'dafcf60ffc3d106cc252a4a30b27e2b6dc88b0f1dc8ecac0066bcca930a73d2b'


def digest(blob):
    return sha256(blob).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def store(path, value):
    payload = json.dumps(value, sort_keys=True, separators=(',',':'), allow_nan=False).encode()
    if path.exists():
        require(path.read_bytes()==payload,'Refusing to overwrite '+path.name)
    else:
        temp=path.with_suffix('.partial')
        temp.write_bytes(payload)
        os.replace(temp,path)
    return digest(payload)


def load(path, pin):
    return json.loads(checked(path,pin))


def catalog(root, out):
    root=root.resolve()
    requests, cases = {}, {}
    def add(case,file,key,primary,secondary,box,**features):
        require(_unit(primary) and _unit(secondary) and (box is None or _box(box)), 'Invalid detector output')
        image=file.resolve()
        require(image==file and image.is_relative_to(root) and image.is_file(), 'Untrusted image reference')
        # One local context crop only where a primary detection is available.
        crop = box if primary>=.20 else None
        identity=digest(json.dumps([key,crop],separators=(',',':')).encode())
        relative=('@/'+str(image.relative_to(out)) if image.is_relative_to(out)
                  else str(image.relative_to(root)))
        requests.setdefault(identity,dict(file=relative,sha=key,crop=crop))
        cases.setdefault(case,[]).append(dict(id=identity,primary=primary,secondary=secondary,**features))

    from scripts import fire_cite_window as cite, fire_shift_replay as shift
    raw=root/'首烟与连续值守实测-0130/人工核验'
    folder=root/'固定机位位移与烟雾时序-0207/定位'
    index=load(folder/'boxes-index.json',shift.BOXES)
    for k,(record,images,votes,_) in sorted(cite.opened(raw).items()):
        require(record['split'] in ('train','val'), 'Restricted camera split')
        packet=load(folder/(k+'.json'),index['views'][k])
        boxes={s['i']:s['box'] for s in shift.packets.verify(packet,index['plan'],k,votes)}
        h=record['human'] if record['role']=='onset' else None
        for i,(photo,vote) in enumerate(zip(images,votes,strict=True)):
            stamp=record['frames'][i]['epoch']
            add('camera/'+k,raw/'frames'/photo['file'],photo['sha256'],vote['yolo11n']['score'],
                vote['temporal']['secondary'],boxes.get(i),stamp=stamp,
                before=stamp-h['L'] if h else None, onset=stamp-h['R'] if h else None,
                split=record['split'],temporal=vote['temporal']['response'])
    require(len(cases)==119 and sum(map(len,cases.values()))==9518,'Incomplete camera replay')

    from scripts import fire_skyline_replay as sky
    still=root/'烟羽背景对照/法国单帧'
    index=load(still/'index.json',sky.STILLS)
    hard={r['sha256']:r['file'] for r in load(root/'外部干扰/manifest.json',sky.HARD)}
    for i,pin in enumerate(index['blocks']):
        block=load(still/f'{i:04d}.json',pin)
        require(block['plan']==index['plan'],'Changed still model')
        for r in block['rows']:
            key=r['key']
            if key in hard:
                add('hard/clear',root/'外部干扰'/hard.pop(key),key,r['primary'][0],r['secondary'][0],r['primary'][1])
    require(not hard and len(cases['hard/clear'])==681,'Missing explicit no-smoke controls')

    base=root/'连续视频/网关逐帧复核'
    index=load(base/'stills/sealed.json',DAYS)
    paths={k:file for file,k in load(base/'stills/plan.json',index['plan'])['images']
           if file.startswith('连续值守对照/')}
    for name,pin in sorted(index['parts'].items()):
        require(Path(name).name==name,'Invalid still block')
        block=load(base/'stills'/name,pin)
        require(block['plan']==index['plan'],'Invalid still replay')
        for r in block['rows']:
            if r['key'] in paths:
                file=root/paths.pop(r['key'])
                add('days/'+file.parent.parent.name,file,r['key'],r['primary'],r['secondary'],r['box'],
                    stamp=int(file.stem))
    require(not paths and sum(len(v) for k,v in cases.items() if k.startswith('days/'))==2880,'Changed camera days')

    for name,pin in FESB.items():
        data=load(root/'独立分割'/(name+'.json'),pin)
        for (number,raw,bmp),r in zip(fesb.archive(root/'事故核对/候选次源',name),data['rows'],strict=True):
            require((number,digest(raw),digest(bmp))==(r['frame'],r['jpeg'],r['bmp']),'Wrong segmentation')
            image=out/'photos'/(r['jpeg']+'.jpg')
            if not image.exists():
                image.write_bytes(raw)
            add('mask/'+name,image,r['jpeg'],r['primary'][0],r['secondary'][0],r['primary'][1],
                frame=number,smoke=bool(fesb.truth(bmp).any()))

    from scripts.fire_interval_replay import LOCKS
    from scripts.fire_wire_probe import source
    ledgers={k:v for filename,sha in LOCKS.items() for k,v in load(base/filename,sha).items()}
    for name,variant in [('pos13','relay'),('neg07','relay'),('neg02','source')]:
        key=name+'/'+variant
        original,_,pts=source(base.parent/'FIRESENSE',name)
        frozen=load(base/key/'result.json',ledgers[key])
        require(frozen['key']==original['sha256'] and [r['pts'] for r in frozen['rows']]==pts,'Bad clock')
        step=ceil(Fraction(1,4)/Fraction(original['time_base']))
        selected=set(range(0,len(pts),step))|{'pos13':{85},'neg07':{94,95},'neg02':{347}}[name]
        for i in sorted(selected):
            r=frozen['rows'][i]
            add('joins/'+name,base/key/f'{i:06d}.jpg',r['jpeg'],r['primary'],r['secondary'],r['box'],frame=i)
    return requests,cases


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    os.umask(0o077)
    out=args.output.resolve()
    require(out.is_relative_to(args.root.resolve()) and out!=args.root.resolve(),'Use a private result directory')
    (out/'photos').mkdir(parents=True,exist_ok=True)
    requests,cases=catalog(args.root,out)
    pin=store(out/'requests.json',requests)
    label=store(out/'reference.json',dict(input=pin,cases=cases))
    print('pictures',len(requests),'crops',sum(bool(v['crop']) for v in requests.values()))
    print('input',pin,'reference',label)


if __name__=='__main__':
    main()
