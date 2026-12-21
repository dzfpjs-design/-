"""Offline French camera ablation. Raw RGB frames, fixed detectors and no feedback writes."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import median
import sys

from scripts.fire_stream_gaps import PINS, load, require, save

REVISION = '79906b89e69188cdd44161e928c465f7a1341093'
FILES = {
    'skysegsmall_sim-opt-fp16.bin':'ff1e18f71dc0a0cf8a56b634c59f68d296deffd015cbed27a6d5e302f991faf2',
    'skysegsmall_sim-opt-fp16.param':'7af3523130445db42d94503558c08ce991932f843b92e4e921c99d732768895e',
    'README.md':'8cd854fa8d61128720354f6d279f7e827f20b4ce18dacdce639d1193a2d74924',
    'LICENSE':'d5bf18adf43d9688ed2908a916fe707882acc844cb51a393c91213d87bbf43ca',
}
FRANCE = '0f479655674346100017db052aeedccf6c0b1ef2a7e28eac6c5b382a7c3f4426'
HISTORY = 'a0c5f568f534ba3329709f2c34b593863e52b0efd551f74212efeb2844f2c9fa'
HARD = '1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'
STILLS = 'd9e8a1555cc73fe37cdd5f610f4c0d23e3fa686c5e1b17696bea2439230d60a7'
SCOPE = dict(deploy=False, acceptance=False, field_evidence=False)
ARMS = ('current','joint','joint_sky','weak','weak_sky')


def read(path, pin):
    require(path.is_file() and path.resolve()==path.absolute())
    data = path.read_bytes()
    require(sha256(data).hexdigest()==pin)
    return data


def candidate(pair):
    for (score,box), floor in zip(pair, (.20,.50), strict=True):
        require(math.isfinite(score) and 0<=score<=1)
        if score>=floor and box:
            x,y,u,v = box
            require(0<=x<u<=1 and 0<=y<v<=1)
            if (u-x)*(v-y)<.15:
                return box
    return None


def records(root):
    french = root/'档案时钟与首烟-0110/法国'
    folder = root/'连续烟羽与云雾对照-0124/双模型'
    calls = load(root/'独立事件与预警核验-0129/弱烟定位/predictions.json',HISTORY)
    pairs = load(folder/'index.json',PINS['双模型'])
    p = load(folder/'plan.json',pairs['plan'])
    samples = load(french/'inputs.json',FRANCE)
    require(len(samples)==len(calls['groups'])==92)
    result = {}
    for seq in samples:
        key = seq['key']
        for f,r in zip(seq['frames'],calls['groups'][key],strict=True):
            k = f['sha256']
            require(k==r['image'] and f['stamp']==r['stamp'] and k not in result)
            row = load(folder/(k+'.json'),pairs['ids'][k])
            require(row['key']==k and row['plan']==pairs['plan'])
            a = row['row']
            weak = candidate(((a['primary'],a['box']),(a['secondary'],a['secondary_box'])))
            base,joint = r['boxes'][:2]
            require((a['primary']>=.50)==r['alarm'] and (not base or base==joint))
            result[k] = dict(file=french/f['file'],alarm=r['alarm'],base=base,joint=joint,
                             weak=weak,stamp=f['stamp'],group=key)
    require(len(result)==584)

    path = root/'烟羽背景对照/法国单帧'
    index = load(path/'index.json',STILLS)
    require(load(path/'plan.json',index['plan'])['original']==[p['primary'],p['secondary']])
    hard = {f['sha256']:f for f in load(root/'外部干扰/manifest.json',HARD)}
    require(len(hard)==681)
    for i,pin in enumerate(index['blocks']):
        block = load(path/f'{i:04d}.json',pin)
        require(block['plan']==index['plan'])
        for a in block['rows']:
            k = a['key']
            if k in hard:
                f = hard.pop(k)
                require(k not in result and (a['primary'][0]>=.50)==bool(a['base']))
                result[k] = dict(file=root/'外部干扰'/f['file'],alarm=bool(a['base']),base=a['base'],
                                 joint=None,weak=candidate((a['primary'],a['secondary'])),group=None,stamp=None)
    require(not hard and len(result)==1265)
    return result


def skyline(probability):
    """Find the bottom of sky connected to the top edge, excluding clipped outlines."""
    import cv2
    import numpy as np
    p = np.asarray(probability)
    require(p.shape==(384,384) and np.isfinite(p).all() and p.min()>=0 and p.max()<=1)
    _, labels = cv2.connectedComponents((p>=.5).astype('uint8'), connectivity=8)
    top = np.unique(labels[0])
    connected = np.isin(labels,top[top!=0])
    levels = 384-np.argmax(connected[::-1],axis=0)
    return [int(v) if 10<=v<=374 else None for v in levels]


def nearby(box, levels):
    if box is None:
        return None
    x,y,u,v = box
    require(0<=x<u<=1 and 0<=y<v<=1 and len(levels)==384)
    center = int((x+u)*192)
    local = [n for n in levels[max(center-2,0):center+3] if n is not None]
    if len(local)<3:
        return None
    return v-median(local)/384


def decide(r, levels):
    """Optional additions only. A camera alarm or prior review can never be removed."""
    current = r['base']
    require(not r['alarm'] or current)
    if current:
        return dict(boxes=[current]*5,offsets=[None,None])
    extras = (r['joint'],r['weak'])
    offsets = [nearby(box,levels) for box in extras]
    boxes = [None]
    for box,offset in zip(extras,offsets,strict=True):
        boxes.extend([box,box if offset is not None and abs(offset)<=.05 else None])
    return dict(boxes=boxes,offsets=offsets)


def setup(path):
    global model
    import cv2
    import ncnn
    cv2.setNumThreads(1)
    model = ncnn.Net()
    model.opt.num_threads = 1
    require(model.load_param(str(path/'skysegsmall_sim-opt-fp16.param'))==0)
    require(model.load_model(str(path/'skysegsmall_sim-opt-fp16.bin'))==0)


def run(job):
    import cv2
    import ncnn
    import numpy as np
    key,file = job
    raw = read(file,key)
    image = cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_COLOR)
    require(image is not None)
    rgb = cv2.cvtColor(cv2.resize(image,(384,384),interpolation=cv2.INTER_LINEAR),cv2.COLOR_BGR2RGB)
    tensor = np.ascontiguousarray(rgb.transpose(2,0,1),dtype='float32')/255.
    inp = ncnn.Mat(tensor).clone()
    extractor = model.create_extractor()
    require(extractor.input('input.1',inp)==0)
    status, mask = extractor.extract('1959')
    require(status==0 and mask.c==1 and mask.h==mask.w==384)
    return key,skyline(np.asarray(mask)[0])


def freeze(root,out):
    import cv2
    import ncnn
    import numpy as np
    for name,pin in FILES.items():
        read(out/name,pin)
    rows = records(root)
    for k,r in rows.items():
        read(r['file'],k)
    keys = sorted(k for k,r in rows.items() if not r['base'] and (r['joint'] or r['weak']))
    plan = save(out/'protocol.json',dict(**SCOPE,arms=ARMS,revision=REVISION,models=FILES,
        source=sha256(Path(__file__).read_bytes()).hexdigest(),versions=[cv2.__version__,ncnn.__version__,np.__version__],
        inputs=[FRANCE,HISTORY,HARD,STILLS,PINS['双模型']],keys=keys))
    cache = out/'curves'
    cache.mkdir(mode=0o700,exist_ok=True)
    require(cache.resolve()==cache.absolute())
    jobs = [(k,rows[k]['file']) for k in keys if not (cache/k).exists()]
    print('pending',len(jobs),'of',len(keys),flush=True)
    with ProcessPoolExecutor(4,initializer=setup,initargs=(out,)) as pool:
        for i,(k,v) in enumerate(pool.map(run,jobs),1):
            save(cache/k,dict(plan=plan,image=k,levels=v))
            if i%50==0:
                print(i,flush=True)
    curves = {}
    for k in keys:
        require(not (cache/k).is_symlink())
        rec = json.loads((cache/k).read_bytes())
        require(rec['image']==k and rec['plan']==plan)
        levels = rec['levels']
        require(len(levels)==384 and all(v is None or type(v) is int and 10<=v<=374 for v in levels))
        curves[k] = levels
    results = {k:dict(**decide(r,curves.get(k)),alarm=r['alarm'],image=k,stamp=r['stamp']) for k,r in rows.items()}
    return save(out/'predictions.json',dict(**SCOPE,plan=plan,results=results,curves=curves))


if __name__=='__main__':
    os.umask(0o077)
    print(freeze(*map(Path,sys.argv[1:])))
