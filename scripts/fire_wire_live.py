"""Paired inference on local RTSP only. No database, external address or task writes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime,timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

HEADER=struct.Struct('>IIqqd')
CLIPS=('pos07','pos13','neg04','neg06')


def decode(every=False):
    import av
    if av.__version__!='16.1.0':
        raise ValueError('Unexpected decoder')
    url=sys.stdin.readline().strip()
    if not re.fullmatch(r'rtsp://127\.0\.0\.1:[0-9]{1,5}/clip[0-9a-f]{24}',url):
        raise ValueError('Local replay only')
    def picture(frame):
        if frame.width*frame.height>16_000_000:
            raise ValueError('Invalid dimensions')
        image=frame.to_image()
        image.thumbnail((1280,720))
        buf=BytesIO()
        image.save(buf,format='JPEG',quality=72,optimize=False)
        raw=buf.getvalue()
        if not 0<len(raw)<=1048576:
            raise ValueError('Invalid camera frame')
        return raw
    options=dict(rtsp_transport='tcp',allowed_media_types='video',protocol_whitelist='rtsp,tcp',
                 rw_timeout='5000000',analyzeduration='500000',probesize='262144')
    with av.open(url,format='rtsp',timeout=(5.,5.),options=options) as stream:
        prior=None
        start=time.monotonic()
        last=0.
        through=None
        for frame in stream.decode(video=0):
            tick=time.monotonic()
            if tick-start>98:
                break
            pts=round(frame.pts*frame.time_base*1000000) if frame.pts is not None else None
            if not every and tick-last<.25:
                prior=(frame,pts)
                continue
            raw=picture(frame)
            neighbor=b''
            stamp=-1
            if (prior and None not in (through,prior[1],pts) and through<prior[1]<pts
                    and pts-prior[1]<=250000 and pts-through<=2000000 and tick-last<=2):
                neighbor=picture(prior[0])
                stamp=prior[1]
            sys.stdout.buffer.write(HEADER.pack(len(raw),len(neighbor),pts if pts is not None else -1,stamp,tick))
            sys.stdout.buffer.write(raw+neighbor)
            sys.stdout.buffer.flush()
            through=pts
            prior=None
            last=tick


def decide(batch,infer,context,pins):
    from scripts.fire_wire_neighbors import confirms,NEIGHBOR
    def run(inputs):
        return infer(inputs,context,pins)
    def row(raw,r):
        return dict(jpeg=sha256(raw).hexdigest(),primary=r['smoke_probability'],box=r['box'],
                    secondary=r['secondary_score'],alarm=r['alarm'],recovered=bool(r.get('compute_recovered')))
    scores=run([(at,raw) for at,raw,*_ in batch])
    results=[dict(row(raw,r),pts=pts,tick=tick) for (_,raw,_,pts,_,tick),r in zip(batch,scores,strict=True)]
    baseline=time.monotonic()
    choices=[]
    if not any(r['alarm'] for r in results):
        choices=[i for i,r in enumerate(results) if batch[i][2] and r['box']
                 and NEIGHBOR['low']<=r['primary']<NEIGHBOR['high']]
    if choices:
        # Do not feed adjacent frames to the temporal history of the main watch.
        inputs=[(batch[i][0],batch[i][2]) for i in choices]
        for i,(_,raw),r in zip(choices,inputs,run(inputs),strict=True):
            previous=dict(row(raw,r),pts=batch[i][4])
            current=results[i]
            current.update(previous=previous,confirmed=confirms([previous,current],1))
    return dict(frames=results,initial=baseline,finished=time.monotonic())


def read(url,decoder,scope,pins,stop,*,phases=1):
    from generic_agents.instance_live_video import _read_exact
    from generic_agents.industry_video_inference import infer
    from scripts.fire_alert_stream import spawn
    contexts=[dict(scope_id=scope,source_id=str(uuid4()),view_id=uuid4().hex,threshold=.5)
              for _ in range(phases)]
    groups=[[] for _ in contexts]
    with ThreadPoolExecutor(max_workers=1) as pool, ExitStack() as stack:
        mode='decode' if phases==1 else 'sequential'
        worker=spawn(stack,[str(decoder),'-u',__file__,mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        worker.stdin.write((url+'\n').encode())
        worker.stdin.close()
        batches=[[] for _ in contexts]
        ordinal=0
        last=None
        lane_pts=[None]*phases
        pending=[]
        while time.monotonic()<stop:
            deadline=min(stop,time.monotonic()+8)
            try:
                size,n,pts,prev,tick=HEADER.unpack(_read_exact(worker,HEADER.size,deadline))
                if not 0<size<=1048576 or not 0<=n<=1048576:
                    raise ValueError('Unbounded replay frame')
                raw=_read_exact(worker,size,deadline)
                neighbor=_read_exact(worker,n,deadline) if n else b''
            except TimeoutError:
                if time.monotonic()+.02<stop:
                    raise
                break
            lane=ordinal%phases
            if phases>1:
                # One 10 fps source, three interleaved 300 ms schedules.
                # No future frames or precomputed scores enter decide().
                if last and last[0]>=0 and pts>=0:
                    if abs(pts-last[0]-100000)>1500:
                        raise ValueError('Source is not a continuous ten fps stream')
                    # A five-frame inference boundary is not a stream break.
                    # Reuse only the immediate predecessor in this same open
                    # connection, after an earlier sample with a valid clock.
                    prior_pts=lane_pts[lane]
                    if prior_pts is not None and 0<=prior_pts<last[0] and pts-prior_pts<=2000000:
                        prev,neighbor=last
                last=(pts,raw)
                lane_pts[lane]=pts
            ordinal+=1
            batch=batches[lane]
            batch.append((datetime.now(timezone.utc),raw,neighbor,pts,prev,tick))
            if len(batch)==5:
                pending.append((lane,pool.submit(decide,batch,infer,contexts[lane],pins)))
                batches[lane]=[]
            while pending and pending[0][1].done():
                which,future=pending.pop(0)
                groups[which].append(future.result())
            if len(pending)>5:
                raise TimeoutError('Inference backlog')
        for i,batch in enumerate(batches):
            if batch:
                pending.append((i,pool.submit(decide,batch,infer,contexts[i],pins)))
    for i,future in pending:
        groups[i].append(future.result())
    return groups[0] if phases==1 else groups


def run(archive,out,grid=False):
    from scripts.fire_alert_stream import relay,spawn
    from scripts.fire_wire_probe import source,encode
    from scripts.fire_alert_video import save
    from scripts.fire_bench import PRIMARY,SECONDARY
    from generic_agents.industry_video_inference import runtime
    from generic_agents.fire_inference_worker import close_workers
    _,decoder,config=runtime()
    pins=[PRIMARY,SECONDARY]
    if pins!=[config['GA_SMOKE_'+name+'_SHA256'] for name in ('PRIMARY','SECONDARY')]:
        raise ValueError('Wrong models')
    out.mkdir(mode=0o700,exist_ok=False)
    scope=str(uuid4())
    with ExitStack() as stack:
        stack.callback(close_workers)
        base=Path(stack.enter_context(tempfile.TemporaryDirectory(dir=out)))
        encoder=os.environ['GA_FIRE_ENCODER']
        names=('pos07',) if grid else CLIPS
        for name in names:
            _,video,_=source(archive,name)
            encode(encoder,video,base/(name+'.mkv'))
        urls=relay(stack,os.environ['GA_FIRE_RELAY'])[:len(names)]
        senders=[spawn(stack,[encoder,'-nostdin','-loglevel','error','-re','-stream_loop','-1',
            '-i',str(base/(name+'.mkv')),'-an','-c:v','copy','-f','rtsp','-rtsp_transport','tcp',url],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL) for name,url in zip(names,urls,strict=True)]
        time.sleep(2)
        stop=time.monotonic()+(69 if grid else 82)
        if grid:
            groups=read(urls[0],decoder,scope,pins,stop,phases=3)
            measurements={f'pos07-{i}':v for i,v in enumerate(groups)}
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                tasks=[pool.submit(read,url,decoder,scope,pins,stop) for url in urls]
                measurements={k:t.result() for k,t in zip(names,tasks,strict=True)}
        if any(t.poll() is not None for t in senders):
            raise RuntimeError('Publisher stopped')
    print(save(out/'results.json',dict(models=pins,history='continuous',measurements=measurements)),flush=True)


def verify(root,plan,pin,results,digest):
    from scripts.fire_alert_video import checked,save
    from scripts.fire_wire_neighbors import confirms,NEIGHBOR
    from scripts.fire_bench import PRIMARY,SECONDARY
    archive=json.loads(checked(plan,pin))['inputs']
    record=json.loads(checked(results,digest))
    if record['models']!=[PRIMARY,SECONDARY] or set(record['measurements']) not in (
            set(CLIPS),{'pos07-0','pos07-1','pos07-2'}):
        raise ValueError('Unexpected stream or model')
    summary={}
    for name,batches in record['measurements'].items():
        key=name.split('-')[0]+'/relay'
        rows=json.loads(checked(root/key/'result.json',archive[key]))['rows']
        lookup={r['jpeg']:i for i,r in enumerate(rows)}
        if len(lookup)!=len(rows):
            raise ValueError('Ambiguous frame match')
        def identify(value):
            i=lookup[value['jpeg']]
            if (abs(rows[i]['primary']-value['primary'])>.0001 or
                    abs(rows[i]['secondary']-value['secondary'])>.0001 or
                    value['alarm']!=(rows[i]['primary']>=NEIGHBOR['high'])):
                raise ValueError('Unexpected decision')
            return i
        count=hits=calls=0
        extra=[]
        delay=[]
        last_tick=None
        previous_pts=None
        for batch in batches:
            frames=batch['frames']
            if not 1<=len(frames)<=5:
                raise ValueError('Invalid delivery')
            alarm=any(frame['alarm'] for frame in frames)
            for frame in frames:
                i=identify(frame)
                if (last_tick is not None and frame['tick']<=last_tick) or not (
                        frame['tick']<=batch['initial']<=batch['finished']):
                    raise ValueError('Noncausal stream result')
                last_tick=frame['tick']
                before=previous_pts
                previous_pts=frame['pts']
                count+=1
                hits+=int(frame['alarm'])
                if 'previous' not in frame:
                    continue
                previous=frame['previous']
                j=identify(previous)
                calls+=1
                if (alarm or i==0 or j+1!=i or frame['primary']<NEIGHBOR['low']
                        or before is None or not 0<=before<previous['pts'] or frame['pts']-before>2000000
                        or not 0<frame['pts']-previous['pts']<=250000
                        or frame['confirmed']!=confirms([previous,frame],1)):
                    raise ValueError('Broken neighbor trial')
                if frame['confirmed']:
                    extra.append((j,i))
                    delay.append(round(batch['finished']-frame['tick'],4))
        if not count:
            raise ValueError('Empty trial')
        summary[name]=dict(frames=count,hits=hits,calls=calls,extra=extra,delay=delay)
    print(save(results.with_name('verified.json'),dict(input=digest,summary=summary)))
    print(summary)


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1] in ('decode','sequential'):
        decode(sys.argv[1]=='sequential')
    elif sys.argv[1]=='verify':
        verify(Path(sys.argv[2]),Path(sys.argv[3]),sys.argv[4],Path(sys.argv[5]),sys.argv[6])
    else:
        run(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),sys.argv[3:]==['grid'])
