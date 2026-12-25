"""Extract distinct local alternatives on open camera records only. No field inference."""
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
import argparse
import os
import time

from generic_agents.smoke_sequence import _box, _unit
from scripts import fire_ridge_proposals as ridge, fire_semantic_transfer as transfer
from scripts import fire_semantic_local as local, fire_shift_packets as packets
from scripts import fire_secondary_capture as capture, fire_semantic_probe as probe
from scripts.fire_semantic_inputs import digest, load, require, store, DAYS

LIMIT = 5
BLOCK = 48
POLICY = dict(min_edge=.002, max_edge=.15, overlap=.50, keep=LIMIT, mirrored=True,
              floor=.05, dual_floor=.02, field_evidence=False, training=False, release=False)


def enabled(row):
    p,q = row['primary'],row['secondary']
    require(_unit(p) and _unit(q),'Invalid detector score')
    return (not row.get('temporal',p>=.5)
            and (max(p,q)>=POLICY['floor'] or min(p,q)>=POLICY['dual_floor']))


def restore(box):
    a,b,c,d = box
    return [1-c,b,1-a,d]


def keep(bank, flipped):
    import cv2
    import numpy as np
    size = bank[:,2:4]-bank[:,:2]
    use = ((size.min(axis=1)>=POLICY['min_edge']) & (size.max(axis=1)<=POLICY['max_edge'])
           & (bank[:,4]>0))
    if not use.any():
        return []
    filtered = bank[use]
    rects = np.column_stack((filtered[:,:2],size[use]))
    indices = cv2.dnn.NMSBoxes((rects*4096).tolist(), filtered[:,4].tolist(), 0., POLICY['overlap'])
    rows = []
    for j in indices[:LIMIT]:
        a,b,c,d,val = filtered[j].tolist()
        box = [a,b,c,d]
        rows.append([val,restore(box) if flipped else box])
    return rows


def start():
    packets.init()
    for m in (packets.detector.primary,packets.detector.secondary):
        m.model = ridge.Output(m.model)


@lru_cache(maxsize=1)
def day_detector():
    from generic_agents.fire_compute import load_detector
    model = load_detector('coreml')
    for m,ref in zip((model.primary,model.secondary),
                     (packets.detector.primary,packets.detector.secondary),strict=True):
        require(m.digest==ref.digest,'Unrecognized control detector')
        m.model = ridge.Output(m.model)
    return model


def extract(job):
    import cv2
    key,root,out,item,expected = job
    image = packets.smoke_detector._decode(local.read(root,out,item))
    detector = day_detector() if key.startswith('days/') else packets.detector
    results = []
    for flipped in (False,True):
        peaks = ridge.observe(detector,cv2.flip(image,1) if flipped else image)
        if not flipped:
            require(peaks[:,0,4].tolist()==expected,'Detector score drift')
        results.extend(keep(bank,flipped) for bank in peaks)
    return dict(key=key,sha=item['sha'],banks=results)


def sources(root,work,out):
    cases,requests,_ = transfer.sets(root,work)
    cases = {k:v for k,v in cases.items() if k.startswith(('camera/','hard/','days/'))}
    require(sum(map(len,cases.values()))==9518+66+2880,'Development data changed')
    days = root/'连续视频/网关逐帧复核/stills'
    ledger = load(days/'sealed.json',DAYS)
    require(load(days/'plan.json',ledger['plan'])['provider']=='coreml','Wrong control runtime')
    needed = {requests[r['id']]['sha'] for k,rs in cases.items() if k.startswith('days/')
              for r in rs if enabled(r)}
    lookup = {}
    (out/'frames').mkdir(exist_ok=True,mode=0o700)
    for packet,pin in ledger['parts'].items():
        require(Path(packet).name==packet,'Invalid day block')
        block = load(days/packet,pin)
        require(block['plan']==ledger['plan'],'Wrong day protocol')
        for row in block['rows']:
            if row['key'] in needed:
                lookup[row['key']] = row
    require(lookup.keys()==needed,'Missing day data')
    jobs = {}
    for name,rows in sorted(cases.items()):
        for i,r in enumerate(rows):
            # Diagnostic R photos are never exempt from the rule when scoring.
            if not enabled(r) and r.get('onset')!=0:
                continue
            item = requests[r['id']]
            if name.startswith('days/'):
                item = capture.encoded_photo(root,work,out,item,lookup[item['sha']])
            else:
                require(not item['file'].startswith('@/'),'Unexpected camera source')
            key = f'{name}/{i}'
            jobs[key] = (key,root,out,item,[r['primary'],r['secondary']])
    return cases,jobs


def protocol():
    import cv2, numpy, onnxruntime, PIL
    from scripts.fire_bench import PRIMARY,SECONDARY
    return dict(policy=POLICY,providers=dict(camera='cpu',days='coreml',hard='cpu'),
                inputs=[probe.INPUT,probe.LABEL,transfer.HARD,DAYS],
                models=[PRIMARY,SECONDARY],code=[digest(Path(path).read_bytes()) for path in (
                    __file__,ridge.__file__,packets.__file__,packets.smoke_detector.__file__,
                    capture.__file__,transfer.__file__,local.__file__)],
                versions=[cv2.__version__,numpy.__version__,onnxruntime.__version__,PIL.__version__])


def verify(row,key,job):
    require(row['key']==key and row['sha']==job[3]['sha'] and len(row['banks'])==4,
            'Candidate belongs to another photograph')
    for bank in row['banks']:
        require(len(bank)<=LIMIT and all(_unit(s) and s>0 and _box(b) is not None for s,b in bank)
                and all(a[0]>=b[0] for a,b in zip(bank,bank[1:])),'Bad region list')


def group(cases,jobs,probe_only):
    first = {f'{k}/{i}' for k,rows in cases.items() for i,r in enumerate(rows) if r.get('onset')==0}
    require(len(first)==109 and first<=jobs.keys(),'Incomplete first observations')
    return [('first',sorted(first))]+([] if probe_only else [('other',sorted(jobs.keys()-first))])


def run(root,work,out,workers,probe_only):
    start_time = time.monotonic()
    cases,jobs = sources(root,work,out)
    plan = store(out/'protocol.json',protocol())
    records = {}
    with ProcessPoolExecutor(max_workers=workers,initializer=start) as pool:
        for stage,keys in group(cases,jobs,probe_only):
            for i in range(0,len(keys),BLOCK):
                name = f'{stage}-{i:05d}.json'
                ref = out/name
                subset = keys[i:i+BLOCK]
                if ref.exists():
                    data = load(ref,(out/(name+'.sha256')).read_text().strip()) if (out/(name+'.sha256')).exists() else None
                else:
                    data = None
                if data is None:
                    data = dict(protocol=plan,rows=list(pool.map(extract,[jobs[k] for k in subset])))
                require(data['protocol']==plan,'Protocol drift')
                for key,row in zip(subset,data['rows'],strict=True):
                    verify(row,key,jobs[key])
                pin = store(ref,data)
                seal = out/(name+'.sha256')
                if not seal.exists():
                    with seal.open('x') as f:
                        f.write(pin)
                records[name] = pin
                print(stage,i+len(subset),len(keys),round(time.monotonic()-start_time,2),flush=True)
    print('sealed',store(out/('first.json' if probe_only else 'all.json'),
                         dict(protocol=plan,first_only=probe_only,parts=records)),flush=True)


def read(root,work,out,pin):
    probed = (out/'first.json').exists() and digest((out/'first.json').read_bytes())==pin
    index = load(out/('first.json' if probed else 'all.json'),pin)
    require(index['first_only'] is probed and load(out/'protocol.json',index['protocol'])==protocol(),
            'Wrong candidate provenance')
    cases,jobs = sources(root,work,out)
    result = {}
    names = set()
    for stage,keys in group(cases,jobs,probed):
        for i in range(0,len(keys),BLOCK):
            name = f'{stage}-{i:05d}.json'
            names.add(name)
            block = load(out/name,index['parts'][name])
            require(block['protocol']==index['protocol'],'Unexpected capture')
            for k,row in zip(keys[i:i+BLOCK],block['rows'],strict=True):
                verify(row,k,jobs[k])
                result[k] = row['banks']
    require(names==index['parts'].keys(),'Unplanned blocks')
    return cases,jobs,result


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','out'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--workers',type=int,default=6)
    parser.add_argument('--first',action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    args.out.mkdir(parents=True,exist_ok=True,mode=0o700)
    run(args.root.resolve(),args.work.resolve(),args.out.resolve(),args.workers,args.first)
