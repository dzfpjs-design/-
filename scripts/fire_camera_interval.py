"""Single fixed-camera development sequence. Annotations never enter the detector."""
from datetime import datetime,timedelta,timezone
from fractions import Fraction
from io import BytesIO
from pathlib import Path
import argparse
import json

from PIL import Image

from scripts.fire_bench import checksum
from scripts.fire_feature_maps import checked,seal,store
from scripts.fire_prior_cues import require

MANIFEST = 'ba09dcececab7a5213c6ad72cf1d98dd86b50060b8a9b4afb490e409f4df09fc'
ARMS = ('original','72','92')


def interval(rows):
    times = [datetime.fromisoformat(item['clock']) for item in rows]
    seconds = [(stamp-times[0]).total_seconds() for stamp in times]
    require(len(rows)==9 and seconds==[0,7,16,23,31,37,46,53,60])
    require(seconds==[v['elapsed_s'] for v in rows])
    require(len({v['frames']['sha256'] for v in rows})==len(rows))
    return rows


def read(folder):
    manifest = json.loads(checked(folder/'manifest.json',MANIFEST))
    return interval(manifest['samples'])


def recode(folder,dest):
    import av
    from generic_agents.instance_live_video_runner import picture
    require(av.__version__=='16.1.0')
    codec = av.CodecContext.create('libx264','w')
    codec.width,codec.height = 1280,720
    codec.pix_fmt = 'yuv420p'
    codec.time_base = Fraction(1,1)
    codec.framerate = Fraction(1,1)
    codec.options = dict(crf='23',preset='veryfast',tune='zerolatency',g='30',bf='0',threads='2')
    decoder = av.CodecContext.create('h264','r')
    decoder.thread_count = 1
    digest = []
    for item in read(folder):
        photo = item['frames']
        with Image.open(BytesIO(checked(folder/photo['file'],photo['sha256']))) as im:
            require(im.size==(1280,720))
            frame = av.VideoFrame.from_image(im.convert('RGB')).reformat(format='yuv420p')
        frame.pts = item['elapsed_s']
        packet, = codec.encode(frame)
        result, = decoder.decode(packet)
        require(not packet.is_corrupt and not result.is_corrupt and result.pts==frame.pts)
        require(result.key_frame==(frame.pts==0))
        output = BytesIO()
        result.to_image().save(output,format='JPEG',quality=92,optimize=False)
        payloads = {'72':picture(result),'92':output.getvalue()}
        files = {q:store(dest/(checksum(raw)+'.jpg'),raw) for q,raw in payloads.items()}
        digest.append(dict(second=frame.pts,frame=photo['sha256'],packet=checksum(bytes(packet)),files=files))
    require(not codec.encode(None) and not decoder.decode(None))
    return seal(dest/'pictures.json',dict(manifest=MANIFEST,frames=digest))


def infer(folder,dest,pin):
    from scripts.fire_camera_jpeg import detector
    from generic_agents.fire_visibility import inspect_frames
    from generic_agents.fire_watch_focus import location,review_cue
    model = detector()
    outputs = json.loads(checked(dest/'pictures.json',pin))
    require(outputs['manifest']==MANIFEST)
    trials = []
    for item,record in zip(read(folder),outputs['frames'],strict=True):
        seconds = item['elapsed_s']
        source = item['frames']
        require(seconds==record['second'] and source['sha256']==record['frame'])
        pictures = {'original':checked(folder/source['file'],source['sha256'])}
        for quality in ('72','92'):
            expected = record['files'][quality]
            pictures[quality] = checked(dest/(expected+'.jpg'),expected)
        scores = {}
        for name,raw in pictures.items():
            # Arbitrary relative clock. Do not assign a local timezone to a filename.
            when = datetime(2000,1,1,tzinfo=timezone.utc)+timedelta(seconds=seconds)
            prediction = model.analyze(raw,captured_at=when,scope_id='research-'+name,
                                       source_id='brison',view_id='200',threshold=.5)
            res, = inspect_frames([prediction],[(when,raw)])
            require(res.get('secondary_score') is not None)
            focus = location(res,.5)
            if not focus and res['category']=='weak' and res['visibility']=='detail':
                focus = review_cue(dict(res,threshold=.5))
            scores[name] = dict(primary=res['smoke_probability'],secondary=res['secondary_score'],
                                first=res.get('box'),second=res.get('secondary_box'),cue=focus,
                                alarm=res['alarm'],follow=res['follow_up'],category=res['category'])
        trials.append(dict(frame=source['sha256'],second=seconds,scores=scores))
    return seal(dest/'predictions.json',dict(input=pin,models=[model.primary.digest,model.secondary.digest],
                                             threshold=.5,records=trials))


def label(data):
    cls,cx,cy,w,h = map(float,data.decode('ascii').split())
    require(cls==1 and w>0 and h>0)
    box = [cx-w/2,cy-h/2,cx+w/2,cy+h/2]
    require(all(0<=v<=1 for v in box))
    return box


def overlap(box,ref):
    if not box:
        return 0.
    a,b,c,d = box
    left,t,right,s = ref
    cross = max(0,min(c,right)-max(a,left))*max(0,min(d,s)-max(b,t))
    return cross/((c-a)*(d-b)+(right-left)*(s-t)-cross)


def compare(folder,dest,pin):
    prediction = json.loads(checked(dest/'predictions.json',pin))
    out = {q:[] for q in ARMS}
    for sample,row in zip(read(folder),prediction['records'],strict=True):
        require(row['frame']==sample['frames']['sha256'] and row['second']==sample['elapsed_s'])
        labels = sample['labels']
        box = label(checked(folder/labels['file'],labels['sha256']))
        for q in ARMS:
            result = row['scores'][q]
            out[q].append(dict(second=row['second'],alarm=result['alarm'],follow=result['follow'],
                              iou={k:overlap(result[k],box) for k in ('first','second','cue')}))
    return seal(dest/'overlap.json',dict(prediction=pin,results=out))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('dest',type=Path)
    pins = parser.add_mutually_exclusive_group()
    pins.add_argument('--pictures')
    pins.add_argument('--predictions')
    args = parser.parse_args()
    if args.pictures:
        print(infer(args.folder,args.dest,args.pictures))
    elif args.predictions:
        print(compare(args.folder,args.dest,args.predictions))
    else:
        print(recode(args.folder,args.dest))
