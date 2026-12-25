"""One traversal of FIRESENSE video, preserving the original exposure clock."""
import argparse
from collections import defaultdict
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import subprocess

from scripts import fire_wire_probe as wire

NAMES = tuple(f'neg{i:02d}' for i in range(1,10))
SMOKE = tuple(f'pos{i:02d}' for i in range(1,14))
HEAD_MS = 18000
TAIL_MS = 12000
GUARD_STEP = 200
TOLERANCE_US = 1200


def need(ok,reason):
    if not ok:
        raise ValueError(reason)


def pin(path):
    return sha256(path.read_bytes()).hexdigest()


def save(path,payload):
    blob = json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    if path.exists():
        need(path.read_bytes()==blob,'Different recording or protocol')
    else:
        tmp = path.with_suffix('.partial')
        tmp.write_bytes(blob)
        os.replace(tmp,path)
    return pin(path)


def neutral_keyframe(encoder, source, dest):
    """Keep the source geometry and codec but erase all content before encoding."""
    import av
    subprocess.run([encoder,'-nostdin','-loglevel','error','-i',str(source),
                    '-vf','lutyuv=y=80:u=128:v=128','-frames:v','1',*wire.ENCODER,
                    '-fps_mode','passthrough',str(dest)],check=True,timeout=30)
    with av.open(str(dest)) as stream:
        packet, = [p for p in stream.demux(video=0) if p.size]
        need(packet.is_keyframe,'Invalid neutral keyframe')
        return bytes(packet)


def publish(encoded,dest,clock,scale,neutral=None):
    """Repeat only a guard outside measurement so the reader can start and drain."""
    import av
    with av.open(str(encoded)) as feed,av.open(str(dest),'w',format='matroska') as out:
        track = out.add_stream_from_template(feed.streams.video[0])
        def emit(buf,key,t):
            pkt = av.Packet(buf)
            pkt.is_keyframe = key
            pkt.stream = track
            pkt.time_base = Fraction(1,1000)
            pkt.pts = pkt.dts = t
            out.mux(pkt)
        n = 0
        for p in feed.demux(video=0):
            if not p.size:
                continue
            if not n:
                origin = p.pts
                guard = neutral or bytes(p)
                need(p.is_keyframe,'Missing initial keyframe')
                for t in range(0,HEAD_MS,GUARD_STEP):
                    emit(guard,True,t)
            wire.exposure(n,p.pts,origin,p.time_base,clock,scale)
            need(p.pts==p.dts,'Unexpected reordered stream')
            last = HEAD_MS+round((p.pts-origin)*p.time_base*1000)
            emit(bytes(p),p.is_keyframe,last)
            n+=1
        need(n==len(clock),'Incomplete original stream')
        for t in range(GUARD_STEP,TAIL_MS+1,GUARD_STEP):
            emit(guard,True,last+t)


def prepare(root,out,name):
    import av
    from generic_agents.instance_live_video_runner import picture
    row,source,times = wire.source(root/'FIRESENSE',name)
    folder = root/'网关逐帧复核'/name/'relay'
    refs = json.loads(wire.checked(folder/'frames.json',(folder/'frames.sha').read_text().strip()))
    need(len(refs)==len(times),'Different reference duration')
    dest = out/(name+'.mkv')
    scale = Fraction(row['time_base'])
    positive = name in SMOKE
    need(positive or name in NAMES,'Unknown camera clip')
    if not dest.exists():
        with TemporaryDirectory(dir=out) as scratch:
            tmp = Path(scratch)/'encoded.mkv'
            wire.encode(os.environ['GA_FIRE_ENCODER'],source,tmp)
            padded = Path(scratch)/'single.mkv'
            neutral = (neutral_keyframe(os.environ['GA_FIRE_ENCODER'],source,Path(scratch)/'guard.mkv')
                       if positive else None)
            publish(tmp,padded,times,scale,neutral)
            os.replace(padded,dest)
    rows, guards = [], []
    with av.open(str(dest)) as stream:
        for frame in stream.decode(video=0):
            ms = round(frame.pts*frame.time_base*1000)-HEAD_MS
            index = len(rows)
            jpeg = sha256(picture(frame)).hexdigest()
            if ms<0 or index>=len(times):
                if positive:
                    lo,hi = frame.to_image().convert('L').getextrema()
                    need(lo==hi and 60<=lo<=90,'Visible content in guard')
                guards.append((ms,jpeg))
                continue
            wire.exposure(index,ms,0,Fraction(1,1000),times,scale)
            need(jpeg==refs[index]['jpeg'] and refs[index]['index']==index
                 and refs[index]['pts']==times[index],'Replayed photograph changed')
            rows.append(dict(ms=ms,jpeg=jpeg))
    need(len(rows)==len(times) and rows[0]['ms']==0,'Missing source frames')
    guard, = {jpeg for _,jpeg in guards}
    need([t for t,_ in guards]==list(range(-HEAD_MS,0,GUARD_STEP))+
         [rows[-1]['ms']+i for i in range(GUARD_STEP,TAIL_MS+1,GUARD_STEP)],'Guard clock changed')
    need(positive or guard==rows[0]['jpeg'],'Changed guard picture')
    need(sum(r['jpeg']==guard for r in rows)==int(not positive),'Ambiguous guard')
    return dict(source=row['sha256'],clock=row['pts_sha256'],reference=pin(folder/'frames.json'),
                media=pin(dest),exposure_seconds=float((times[-1]-times[0])*scale),frames=rows,
                **({'neutral':guard} if positive else {}))


def bind(rows,shots,neutral=None):
    """Find a single time offset for the reader using only unique, non-guard JPEGs."""
    lookup = defaultdict(list)
    for i,r in enumerate(rows):
        lookup[r['jpeg']].append((i,r['ms']*1000))
    guard = neutral or rows[0]['jpeg']
    need(len(lookup.get(guard,()))==int(neutral is None),'Ambiguous first frame')
    offsets = []
    for shot in shots:
        jpeg,pts = shot['jpeg'],shot['pts']
        need((jpeg==guard or jpeg in lookup) and type(pts) is int,'Foreign capture or missing clock')
        if jpeg!=guard and len(lookup[jpeg])==1:
            offsets.append(pts-lookup[jpeg][0][1])
    need(len(offsets)>=2 and max(offsets)-min(offsets)<=2*TOLERANCE_US,'Cannot align stream clock')
    anchor = (max(offsets)+min(offsets))//2
    aligned = []
    for i,shot in enumerate(shots):
        pts = shot['pts']
        need(not i or shots[i-1]['pts']<pts,'Repeated or reordered exposure')
        t = pts-anchor
        if shot['jpeg']==guard:
            need(t<=(-TOLERANCE_US if neutral else TOLERANCE_US) or
                 t>rows[-1]['ms']*1000+TOLERANCE_US,'Guard inside measured clip')
            continue
        matches = [idx for idx,us in lookup[shot['jpeg']] if abs(us-t)<=TOLERANCE_US]
        need(len(matches)==1 and (not aligned or matches[0]>aligned[-1][0]),'Duplicate or displaced sample')
        aligned.append((matches[0],shot))
    return aligned


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('--smoke',action='store_true')
    a = parser.parse_args()
    os.umask(0o077)
    a.out.mkdir(exist_ok=True,mode=0o700)
    files = {}
    for name in (SMOKE if a.smoke else NAMES):
        entry = prepare(a.root.resolve(),a.out,name)
        files[name] = save(a.out/(name+'.json'),entry)
        print(name,len(entry['frames']),round(entry['exposure_seconds'],3),flush=True)
    print('seal',save(a.out/'index.json',dict(source=wire.MANIFEST,files=files,
          guards=[HEAD_MS,TAIL_MS],interval=GUARD_STEP,acceptance=False,field_evidence=False)))


if __name__=='__main__':
    main()
