"""Paired, opened development stills only. No runtime controls, labels or training during inference."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from multiprocessing import get_context
from pathlib import Path
import struct
import subprocess
import sys

from generic_agents.smoke_sequence import _aligned, _box, _unit
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_rtdetr_private import verified


def request(p, a, s, b):
    """Keep high-priority same-frame checks separate from the new, small co-located ones."""
    check(_unit(p) and _unit(s))
    if p >= .5 or not _box(a):
        return None
    if p >= .4:
        return 'existing'
    if p >= .10 and s >= .05 and _box(b) and _aligned(a,b,.5) and all(
            (r-l)*(y-x) < 1/64 for l,x,r,y in (a,b)):
        return 'small'
    return None


def read(stream, maximum):
    n, = struct.unpack('>I',stream.read(4))
    check(0 < n <= maximum)
    data = stream.read(n)
    check(len(data)==n)
    return data


def send(stream, data):
    stream.write(struct.pack('>I',len(data)))
    stream.write(data)
    stream.flush()


def decode():
    import av
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    from scripts.fire_gateway_keyframes import keyframe
    check(av.__version__=='16.1.0')
    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    while incoming.read(1)==b'F':
        with Image.open(BytesIO(read(incoming,12<<20)),formats=('JPEG',)) as image:
            check(0 < image.width*image.height <= 16_000_000)
            frame,packet = keyframe(image.convert('RGB'))
        send(outgoing,bytes.fromhex(packet))
        send(outgoing,picture(frame))
        if incoming.read(1)==b'Y':
            send(outgoing,picture(frame,quality=90))
            full = frame.to_image()
            send(outgoing,struct.pack('>II',*full.size)+full.tobytes())
            full.thumbnail((1600,1600))
            detail = BytesIO()
            full.save(detail,format='JPEG',quality=95,optimize=False)
            send(outgoing,detail.getvalue())


def setup(python):
    global decoder
    from multiprocessing.util import Finalize
    from scripts import fire_lens_detect as lens
    lens.init()
    decoder = subprocess.Popen([python,'-B','-m','scripts.fire_exposure_pair','decode'],
                               stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    def finish():
        decoder.stdin.close()
        decoder.stdout.close()
        decoder.wait(timeout=10)
    Finalize(None,finish,exitpriority=10)


def paired(root, meta):
    import numpy as np
    from generic_agents.smoke_detector import _decode
    from scripts.fire_lens_detect import pair
    key,filename,expected=meta
    path=root/filename
    check(path.resolve().is_relative_to(root))
    blob=verified(path,key)
    src,sink=decoder.stdout,decoder.stdin
    sink.write(b'F')
    send(sink,blob)
    packet=read(src,32)
    jpeg=read(src,1<<20)
    normal=sha256(jpeg).hexdigest()
    check(len(packet)==32 and (not expected or expected==normal),'Different gateway thumbnail')
    frame=_decode(jpeg)
    p,a=pair.primary(frame)
    # No secondary score can affect the decision outside this interval.
    s,b=pair.secondary(frame) if .10<=p<.40 else (0,None)
    kind=request(p,a,s,b)
    result=dict(key=key,normal=normal,packet=packet.hex(),primary=[p,a],
                secondary=[s,b] if .10<=p<.40 else None,request=kind,size=len(jpeg))
    sink.write(b'Y' if kind else b'N')
    sink.flush()
    if kind:
        q=read(src,1<<20)
        rgb=read(src,48_000_008)
        large=read(src,12<<20)
        w,h=struct.unpack('>II',rgb[:8])
        check(len(rgb)==8+3*w*h)
        native=np.frombuffer(rgb,np.uint8,offset=8).reshape((h,w,3))[:,:,::-1].copy()
        result.update(high=pair.primary(_decode(q)),native=pair.primary(native),
                      larger=pair.primary(_decode(large)) if len(large)<=1<<20 else None,
                      high_sha=sha256(q).hexdigest(),native_sha=sha256(rgb).hexdigest(),
                      larger_sha=sha256(large).hexdigest(),extra=len(large))
    return result


def execute(job):
    root,out,plan,meta=job
    dest=out/'rows'/(meta[0]+'.json')
    if not dest.exists():
        item=dict(plan=plan,values=paired(root,meta))
        freeze(dest,dict(row=item,sha=digest(item)))
    check(not dest.is_symlink())
    data=dest.read_bytes()
    record=json.loads(data)
    row=record['row']
    values=row['values']
    check(row['plan']==plan and values['key']==meta[0] and digest(row)==record['sha']
          and (not meta[2] or meta[2]==values['normal']),'Unexpected checkpoint')
    return meta[0],sha256(data).hexdigest()


def population(root):
    from scripts.fire_rtdetr_private import inputs
    archive=inputs(root)
    match={k:s for k,s,_,part in archive if part=='gateway'}
    rows=[(k,f,match.get(k)) for k,_,f,part in archive if part=='original']
    check(len(rows)==len(set(x[0] for x in rows))==4767 and sum(bool(r[2]) for r in rows)==450)
    return rows


def run(root,out,python):
    import cv2,onnxruntime
    from scripts.fire_bench import PRIMARY,SECONDARY
    from scripts.fire_gateway_keyframes import OPTIONS
    root=root.resolve()
    out.mkdir(mode=0o700,exist_ok=True)
    private_folder(out)
    (out/'rows').mkdir(mode=0o700,exist_ok=True)
    private_folder(out/'rows')
    rows=population(root)
    plan=freeze(out/'plan.json',dict(protocol='opened_same_exposure_v1',input=digest(rows),
        code=sha256(Path(__file__).read_bytes()).hexdigest(),opencv=cv2.__version__,
        runtime=onnxruntime.__version__,models=[PRIMARY,SECONDARY],keyframe=OPTIONS,
        training=False,acceptance=False,field_evidence=False))
    jobs=[(root,out,plan,r) for r in rows]
    hashes={}
    with ProcessPoolExecutor(6,mp_context=get_context('spawn'),initializer=setup,initargs=(python,)) as pool:
        for i,(key,pin) in enumerate(pool.map(execute,jobs),1):
            hashes[key]=pin
            if i==49:
                print('first',freeze(out/'first.json',dict(plan=plan,images=hashes)),flush=True)
            if i%300==0:
                print(i,flush=True)
    print('complete',freeze(out/'index.json',dict(plan=plan,images=hashes)),flush=True)


if __name__=='__main__':
    if sys.argv[1:] == ['decode']:
        decode()
    else:
        run(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
