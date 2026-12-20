"""Isolated camera replay. Freeze the decoder JPEGs before comparing sampling policies."""
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from scripts.fire_alert_video import MANIFEST, checked, save
from scripts.fire_clock_probe import save_receipt

GROUP = ('pos07','pos13','neg07','neg01','neg06','neg04','pos02','pos04')
ENCODER = ('-an','-c:v','libx264','-tune','zerolatency','-g','5','-bf','0',
           '-preset','veryfast','-crf','13','-pix_fmt','yuv420p')
BLOCK = 100


def label(row):
    return Path(row['file']).name[4:9]


def source(root, name):
    entries = json.loads(checked(root/'manifest.json',MANIFEST))
    row, = [r for r in entries if label(r)==name]
    video = (root/row['file']).resolve()
    times = (root/row['pts_file']).resolve()
    if not all(p.is_relative_to(root) for p in (video,times)):
        raise ValueError('Outside input archive')
    checked(video,row['sha256'])
    clock = json.loads(checked(times,row['pts_sha256']))
    if len(clock)!=row['decoded_frames'] or any(b<=a for a,b in zip(clock,clock[1:])):
        raise ValueError('Source time mismatch')
    return row,video,clock


def exposure(index, stamp, origin, scale, clock, base):
    if index>=len(clock) or stamp is None or origin is None or scale<=0:
        raise ValueError('Missing exposure')
    if abs((stamp-origin)*scale-(clock[index]-clock[0])*base)>Fraction(1,1000):
        raise ValueError('Transcoded timeline diverged')


def encode(encoder,video,encoded):
    subprocess.run([encoder,'-nostdin','-loglevel','error','-i',str(video),*ENCODER,
                    '-fps_mode','passthrough',str(encoded)],check=True,timeout=120)


def freeze(root, output, name, variant):
    import av
    import PIL
    if av.__version__!='16.1.0' or variant not in ('source','relay','relay90'):
        raise ValueError('Unexpected decoder or variant')
    row,video,clock = source(root,name)
    target = output/name/variant
    target.mkdir(parents=True,exist_ok=True,mode=0o700)
    encoder = os.environ['GA_FIRE_ENCODER']
    version = subprocess.check_output([encoder,'-version']).splitlines()[0].decode()
    config = dict(manifest=MANIFEST,video=row['sha256'],av=av.__version__,
                  pillow=PIL.__version__,variant=variant,ffmpeg=version,options=ENCODER)
    save(target/'settings.json',config)
    lock = target/'frames.sha'
    if lock.exists():
        frames = json.loads(checked(target/'frames.json',lock.read_text()))
        if len(frames)!=len(clock):
            raise ValueError('Invalid frame count')
        return
    with TemporaryDirectory(dir=target) as folder:
        if variant in ('relay','relay90'):
            encoded = Path(folder)/'relay.mkv'
            encode(encoder,video,encoded)
            video=encoded
        frames=[]
        with av.open(str(video)) as stream:
            for i,frame in enumerate(stream.decode(video=0)):
                if not i:
                    origin=frame.pts
                exposure(i,frame.pts,origin,frame.time_base,clock,Fraction(row['time_base']))
                if frame.width!=row['width'] or frame.height!=row['height']:
                    raise ValueError('Changed geometry')
                extra = {}
                if variant == 'relay90':
                    from generic_agents.instance_live_video_runner import picture
                    extra['paired'] = sha256(picture(frame)).hexdigest()
                    raw = picture(frame, quality=90)
                else:
                    image=frame.to_image()
                    image.thumbnail((1280,720))
                    data=BytesIO()
                    image.save(data,format='JPEG',quality=72,optimize=False)
                    raw=data.getvalue()
                tag=sha256(raw).hexdigest()
                path=target/f'{i:06}.jpg'
                if path.exists():
                    checked(path,tag)
                else:
                    tmp=path.with_suffix('.part')
                    tmp.write_bytes(raw)
                    tmp.replace(path)
                frames.append(dict(index=i,pts=clock[i],jpeg=tag,bytes=len(raw),**extra))
    if len(frames)!=len(clock):
        raise ValueError('Incomplete playback')
    save_receipt(lock,save(target/'frames.json',frames))


def prepare():
    from generic_agents.fire_compute import load_detector
    global model,cpu
    model=load_detector(os.environ.get('GA_SMOKE_PROVIDER','cpu'))
    cpu=None


def scores(job):
    from scripts.fire_bench import PRIMARY, SECONDARY
    from generic_agents.smoke_detector import _decode
    global cpu
    if (model.primary.digest,model.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Model mismatch')
    root,output,name,variant = job
    row,_,clock=source(root,name)
    target=output/name/variant
    subprocess.run([os.environ['GA_VIDEO_DECODER_PYTHON'],'-m','scripts.fire_wire_probe',
                    'freeze',str(root),str(output),name,variant],check=True,timeout=300)
    receipt=(target/'frames.sha').read_text()
    frames=json.loads(checked(target/'frames.json',receipt))
    plan=save(target/'plan.json',dict(primary=PRIMARY,secondary=SECONDARY,frames=receipt,
              provider=os.environ.get('GA_SMOKE_PROVIDER','cpu'),threshold=.5))
    result=[]
    for start in range(0,len(frames),BLOCK):
        path=target/f'scores-{start:05}.json'
        lock=path.with_suffix('.sha')
        block=frames[start:start+BLOCK]
        if lock.exists():
            saved=json.loads(checked(path,lock.read_text()))
            if saved['plan']!=plan or [v['jpeg'] for v in saved['rows']]!=[r['jpeg'] for r in block]:
                raise ValueError('Mismatched score checkpoint')
            result.extend(saved['rows'])
            continue
        batch=[]
        for i,frame in enumerate(block,start):
            if frame['index']!=i or clock[i]!=frame['pts']:
                raise ValueError('Misaligned input')
            image=_decode(checked(target/f'{i:06}.jpg',frame['jpeg']))
            score,box=model.primary(image)
            aux,aux_box=model.secondary(image)
            if abs(score-.5)<=.0001 and os.environ.get('GA_SMOKE_PROVIDER')=='coreml':
                from generic_agents.fire_compute import load_detector
                cpu=cpu or load_detector('cpu')
                score,box=cpu.primary(image)
                aux,aux_box=cpu.secondary(image)
            batch.append(dict(frame=i,jpeg=frame['jpeg'],pts=clock[i],primary=score,box=box,
                              secondary=aux,secondary_box=aux_box))
        save_receipt(lock,save(path,dict(plan=plan,rows=batch)))
        result.extend(batch)
    digest=save(target/'result.json',dict(key=row['sha256'],plan=plan,rows=result))
    print(name,variant,len(result),sum(v['primary']>=.5 for v in result),
          round(max(v['primary'] for v in result),5),flush=True)
    return name+'/'+variant,digest


def run(root,output,names,workers,*,detail=False):
    if not names or len(names)!=len(set(names)) or not 1<=workers<=4:
        raise ValueError('Use distinct clips and one to four model processes')
    variants = ('relay90',) if detail else ('source','relay')
    jobs=[(root,output,n,v) for n in names for v in variants]
    output.mkdir(parents=True,exist_ok=True,mode=0o700)
    with ProcessPoolExecutor(max_workers=workers,initializer=prepare) as pool:
        locked=dict(pool.map(scores,jobs))
    save(output/(('detail-' if detail else 'lock-')+sha256(','.join(names).encode()).hexdigest()[:12]+'.json'),locked)


if __name__=='__main__':
    os.umask(0o077)
    _,mode,src,dest,*args=sys.argv
    if mode=='freeze':
        freeze(Path(src).resolve(),Path(dest).resolve(),*args)
    elif mode in ('probe','detail'):
        run(Path(src).resolve(),Path(dest).resolve(),args[1:] or GROUP,int(args[0]),detail=mode=='detail')
    else:
        raise SystemExit('Expected probe or freeze')
