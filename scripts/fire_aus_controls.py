"""Sample one exposure per half-hour step of the GWFP stress test, independent of detections."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

from scripts import fire_aus_replay as trial, fire_bench as bench, fire_extra_fog as fog
from scripts.fire_feature_maps import seal, store, digest, checked
from scripts.fire_fresh_source import require
from scripts.fire_sensor_size import render, PROFILES

PICKS = range(0,180,30)


def parts(size):
    w, h = size
    x, y = round(.6*w), round(.6*h)
    return [(a,b,a+x,b+y) for b in (0,h-y) for a in (0,w-x)]


def project(window, size, box):
    if box is None:
        return None
    a,b,c,d = box
    left,top,right,bottom = window
    require(0 <= a < c <= 1 and 0 <= b < d <= 1, 'Box out of bounds')
    width,height = right-left,bottom-top
    return [(left+a*width)/size[0], (top+b*height)/size[1],
            (left+c*width)/size[0], (top+d*height)/size[1]]


def decode(out, source):
    import av
    from generic_agents.instance_live_video_runner import picture, _angle
    entry, path, frames, _ = source
    video = checked(path/'video.mp4',entry['video'])
    records = []
    with av.open(BytesIO(video),mode='r',format='mp4',options={'protocol_whitelist':'pipe'}) as reader:
        stream, = reader.streams.video
        stream.thread_count = 2
        for frame, item in zip(reader.decode(stream),frames,strict=True):
            if item['i'] not in PICKS:
                continue
            require(frame.pts==item['pts'] and _angle(frame)==0 and digest(picture(frame))==item['watch'],
                    'Unexpected exposure')
            raw = frame.to_image()
            key = item['watch']
            images = []
            for i, crop in enumerate(parts(raw.size)):
                _, jpeg = render(raw.crop(crop), PROFILES['normal'])
                images.append(store(out/key/f'{i}.jpg',jpeg))
            records.append(dict(key=key, size=raw.size, images=images, pts=frame.pts))
    require(len(records)==len(PICKS),'Missing control')
    return dict(items=records, video=entry['video'], kind=entry['item']['kind'])


def prepare(root, out):
    with ThreadPoolExecutor(3) as pool:
        groups = list(pool.map(lambda g:decode(out,g), fog.sources(root/'早期烟羽白化-1218')))
    require(len(groups)==20 and len({r['key'] for g in groups for r in g['items']})==120,'Duplicate controls')
    print('views',seal(out/'views.json',dict(groups=groups,sampling=digest(Path(__file__).read_bytes()),
                                              archive=fog.BASELINE,models=trial.MODELS)))


def predict(out, pin, root):
    from generic_agents.fire_compute import load_detector
    ledger = json.loads(checked(out/'views.json',pin))
    require(ledger['sampling']==digest(Path(__file__).read_bytes()) and ledger['models']==list(trial.MODELS),
            'Control protocol changed')
    pair=load_detector('coreml')
    require([pair.primary.digest,pair.secondary.digest]==list(trial.MODELS[:2]),'Wrong weights')
    third=bench.Candidate(root/'盲测/pyronear11.onnx')
    files={}
    for group in ledger['groups']:
        for item in group['items']:
            key=item['key']
            path=out/key/'scores.json'
            if not path.exists():
                views=[]
                for i,(window,sha) in enumerate(zip(parts(item['size']),item['images'],strict=True)):
                    image=bench._decode(checked(path.parent/f'{i}.jpg',sha))
                    replies=[]
                    for detector in (pair.primary,pair.secondary,third):
                        score,box=detector(image)
                        require(0<=score<=1,'Wrong confidence')
                        replies.append((score,project(window,item['size'],box)))
                    views.append(replies)
                seal(path,dict(views=views,input=pin,key=key))
            score=json.loads(path.read_bytes())
            require(score['key']==key and score['input']==pin,'Outdated block')
            files[key]=digest(path.read_bytes())
        print('checked',len(files),flush=True)
    print('scores',seal(out/'index.json',dict(files=files,input=pin)))


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('--predict')
    args=cli.parse_args()
    out=args.root/trial.aus.HOME/'controls'
    if args.predict:
        predict(out,args.predict,args.root)
    else:
        prepare(args.root,out)
