"""Private, offline RT-DETR v2 replay. No training, services, field writes or unpublished cohorts."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from multiprocessing import get_context
import os
from pathlib import Path
from time import perf_counter

from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

# Fire/smoke detection model by FireViewer. No model redistribution.
REV = '5ccbb45646be10023fe0e5d9928f2f06955f7e5a'
ORIGIN = 'https://huggingface.co/fireviewer/litert-models/tree/'+REV+'/models/fireviewer_rtdetr_v2_r50_learning'
MODEL = 'cd2c38cf21c139cf1f9fac45b4ccd6570b8cc3d8d4e5af21561e81c4e13ca565'
CONFIG = '0d2b0ebf481f493faeb7177b13ceeb61fa82b84f75d05beb7ce96e652b9e651e'
RUNTIME = '2.5.0'
POLICIES = dict(default=.1, comparison=.02)
SIZE = 768


def verified(path,pin):
    check(path.is_file() and path.resolve()==path and not path.is_symlink(),'Missing or redirected file')
    data = path.read_bytes()
    check(sha256(data).hexdigest()==pin,'File hash mismatch')
    return data


def convert(y):
    """Check both exports of the same 300 queries. The score in detections is already activated."""
    import numpy as np
    for key,shape in [('logits',(1,300,2)),('boxes',(1,300,4)),('detections',(1,6,300))]:
        v = y[key]
        check(v.shape==shape and v.dtype==np.float32 and np.isfinite(v).all(),'Unexpected output')
    rows = y['detections'][0].T
    boxes,scores = rows[:,:4]/SIZE,rows[:,4:]
    check(np.allclose(boxes,y['boxes'][0],rtol=0,atol=2e-5)
          and (boxes>=0).all() and (boxes<=1.00001).all(),'Invalid RT-DETR coordinates')
    expected = 1/(1+np.exp(-np.clip(y['logits'][0],-80,80)))
    check(np.allclose(scores,expected,rtol=0,atol=2e-5)
          and (scores>=0).all() and (scores<=1).all(),'Wrong output layout or activation')
    out = {}
    for label,col in [('smoke',0),('flame',1)]:
        idx = int(scores[:,col].argmax())
        x,y,w,h = map(float,boxes[idx])
        x1,x2 = max(0.,x-w/2),min(1.,x+w/2)
        y1,y2 = max(0.,y-h/2),min(1.,y+h/2)
        check(x1<x2 and y1<y2,'Invalid winning box')
        out[label] = dict(score=float(scores[idx,col]),box=[x1,y1,x2,y2])
    return out


def init(package):
    global infer
    from importlib.metadata import version
    import cv2
    from ai_edge_litert.interpreter import Interpreter, OpResolverType
    cv2.setNumThreads(1)
    check(version('ai-edge-litert')==RUNTIME)
    cfg = json.loads(verified(package/'android_model_config.json',CONFIG))
    check(cfg['threshold']==POLICIES['default'] and cfg['resizeMode']=='stretch'
          and cfg['inputWidth']==cfg['inputHeight']==SIZE and cfg['inputLayout']=='NCHW'
          and cfg['labels']==['smoke_visible','flame_visible'] and cfg['isRgb'])
    model = Interpreter(model_content=verified(package/'model.tflite',MODEL),num_threads=2,
                        experimental_op_resolver_type=OpResolverType.BUILTIN_WITHOUT_DEFAULT_DELEGATES)
    check(model.get_signature_list()['infer']==dict(inputs=['x'],outputs=['boxes','detections','logits']))
    infer = model.get_signature_runner('infer')


def predict(raw):
    import cv2
    from generic_agents.smoke_detector import _decode
    pixels = cv2.resize(_decode(raw),(SIZE,SIZE),interpolation=cv2.INTER_LINEAR)
    x = cv2.dnn.blobFromImage(pixels,swapRB=True)
    x /= 255
    return convert(infer(x=x))


def inputs(root):
    from scripts import fire_auxiliary_score as baseline, fire_area_match_score as gateway
    from scripts.fire_onset import require
    events,days = baseline.join(root)
    days = [r for r in days if r['part'] in ('watch','clear')]
    frames,photos,_,_ = gateway.load(root)
    first = {r['key'] for r in events if r['truth'] and 0<=r['t']<=60}
    require(len(first)==49 and len(events)==1887 and len(days)==2880 and len(photos)==462,
            'Changed opened population')
    rows = []
    for r in events+days:
        key = r['key']
        rows.append((key,key,r['file'],'original'))
    for key,raw in photos.items():
        require(key in frames,'Unrecognized gateway picture')
        rows.append((key,sha256(raw).hexdigest(),f'远近烟羽同屏-1219/archive/{key}/0.jpg','gateway'))
    check(first<=photos.keys() and len(set(r[1] for r in rows))==len(rows))
    rows.sort(key=lambda row:(row[0] not in first,row[0],row[3]))
    for _,_,path,_ in rows:
        check((root/path).resolve().is_relative_to(root),'Escaping archive')
    return rows


def one(task):
    root,out,pin,row = task
    key,sha,path,stream = row
    name = out/'rows'/(sha+'.json')
    raw = verified(root/path,sha)
    if not name.exists():
        start = perf_counter()
        heads = predict(raw)
        cost = round((perf_counter()-start)*1000,3)
        info = dict(plan=pin,key=key,image=sha,stream=stream,heads=heads,ms=cost)
        freeze(name,dict(info=info,checksum=digest(info)))
    check(not name.is_symlink())
    blob = name.read_bytes()
    item = json.loads(blob)
    info = item['info']
    check(item['checksum']==digest(info) and (info['key'],info['image'],info['stream'],info['plan'])==
          (key,sha,stream,pin),'Invalid checkpoint')
    return sha,sha256(blob).hexdigest()


def run(root,package,out,workers):
    from importlib.metadata import version
    import cv2,numpy
    check(1<=workers<=24 and out.resolve()==out.absolute())
    out.mkdir(mode=0o700,exist_ok=True)
    private_folder(out)
    (out/'rows').mkdir(mode=0o700,exist_ok=True)
    private_folder(out/'rows')
    rows = inputs(root)
    plan = dict(acceptance=False,field_evidence=False,training=False,source=ORIGIN,model=MODEL,config=CONFIG,
                policies=POLICIES,code=sha256(Path(__file__).read_bytes()).hexdigest(),
                engine=version('ai-edge-litert'),cv=cv2.__version__,numpy=numpy.__version__,
                workers=workers,threads=2,population=digest(rows),n=len(rows))
    pin = freeze(out/'plan.json',plan)
    jobs = [(root,out,pin,row) for row in rows]
    hashes = {}
    start = perf_counter()
    with ProcessPoolExecutor(workers,initializer=init,initargs=(package,),mp_context=get_context('spawn')) as pool:
        for i,(sha,p) in enumerate(pool.map(one,jobs),1):
            hashes[sha] = p
            if i in (1,98,len(rows)) or i%100==0:
                print(i,len(rows),round(perf_counter()-start,2),flush=True)
            if i==98:
                print('early',freeze(out/'early.json',dict(plan=pin,images=hashes)),flush=True)
    check(len(hashes)==len(rows))
    print('complete',freeze(out/'index.json',dict(plan=pin,images=hashes)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root','package','out'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--workers',type=int,default=4)
    args = parser.parse_args()
    run(args.root.resolve(),args.package.resolve(),args.out,args.workers)
