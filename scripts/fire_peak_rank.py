"""Group the two detector outputs and reflections by location, then rerank locally."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
from time import perf_counter

from generic_agents.smoke_sequence import _box, _unit
from scripts import fire_secondary_regions as frozen, fire_semantic_local as local
from scripts.fire_semantic_inputs import digest, load, require, store
from scripts.fire_stream_gaps import iou

RULE = dict(floor=.02, ranks=3, overlap=.45, regions=3, calibration=0.,
            training=False, field_evidence=False, acceptance=False, automatic_alert=False)
BLOCK = 128


def cluster(banks):
    """One contribution per transform and detector, with no transitive box chains."""
    require(len(banks)==4,'Four banks required')
    options = []
    for index,bank in enumerate(banks):
        for rank,(s,b) in enumerate(bank[:RULE['ranks']]):
            require(_unit(s) and _box(b) is not None,'Bad peak')
            if s>=RULE['floor']:
                options.append((s,index,rank,b))
    options.sort(key=lambda x:-x[0])
    candidates = []
    for _,_,_,anchor in options:
        members = {}
        for s,i,j,b in options:
            if i not in members and iou(b,anchor)>=RULE['overlap']:
                members[i] = (s,j,b)
        if len(members)<2:
            continue
        # Do not count reflections as independent cameras or detectors.
        if len({i%2 for i in members})<2:
            continue
        weight = sum(math.sqrt(s) for s,_,_ in members.values())
        box = [sum(math.sqrt(s)*b[j] for s,_,b in members.values())/weight for j in range(4)]
        if any(iou(b,box)<RULE['overlap'] for _,_,b in members.values()):
            continue
        values = [members.get(i,(0.,))[0] for i in range(4)]
        strength = sum(math.sqrt(s) for s in values)/4
        candidates.append(dict(box=box,values=values,strength=strength,
                               rank=[members[i][1]+1 if i in members else None for i in range(4)]))
    result = []
    for item in sorted(candidates,key=lambda c:-c['strength']):
        if all(iou(item['box'],k['box'])<RULE['overlap'] for k in result):
            result.append(item)
        if len(result)==RULE['regions']:
            break
    return result


def identify():
    return dict(classifier=frozen.capture.TRANSFER,code=digest(Path(__file__).read_bytes()),
                policy=RULE,region_loader=digest(Path(frozen.__file__).read_bytes()))


def schedule(root,work,out,seal):
    from scripts import fire_peak_capture as cap
    directory = out/'proposals'
    require(digest((directory/'all.json').read_bytes())==seal,'Need the full sequence')
    cases,jobs,banks = cap.read(root,work,directory,seal)
    frames,assignments = {},{}
    for key in sorted(banks):
        name,n = key.rsplit('/',1)
        row = cases[name][int(n)]
        if not cap.enabled(row):
            continue
        assignments[key] = cluster(banks[key])
        for idx,proposal in enumerate(assignments[key]):
            frames[f'{key}/{idx}'] = dict(jobs[key][3],crop=proposal['box'])
    require(frames,'Missing grouped peaks')
    return dict(task=identify(),seal=seal,frames=frames,assignments=assignments),cases,jobs,banks


def groups(manifest):
    names = sorted(manifest['frames'])
    return {f'{i:05d}.json':names[i:i+BLOCK] for i in range(0,len(names),BLOCK)}


def infer(root,work,out,previous,weights,device,pin):
    import numpy as np
    import torch,transformers,cv2,PIL
    manifest = load(out/'areas.json',pin)
    require(manifest['task']==identify(),'Unrecognized proposal selection')
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    _,model,train,_,_ = frozen.inputs(root,work,previous)
    block = out/'local'
    block.mkdir(mode=0o700,exist_ok=True)
    plan = store(block/'plan.json',dict(proposals=pin,task=identify(),device=device,
                 versions=[cv2.__version__,torch.__version__,np.__version__,PIL.__version__,transformers.__version__]))
    frames = manifest['frames']
    distinct = {v['sha']:v for v in frames.values()}
    print('images',len(distinct),'regions',len(frames),flush=True)
    with ThreadPoolExecutor(6) as pool:
        require(not local.distinct(root,root,out/'proposals',train,distinct,pool),'Training overlap')
        predict = local.encoder(weights,device)
        hashes = {}
        for name,keys in groups(manifest).items():
            file = block/name
            marker = file.with_suffix('.sha256')
            if marker.exists():
                sig = marker.read_text().strip()
            else:
                t = perf_counter()
                x = local.features([frames[k] for k in keys],root,out/'proposals',predict,pool)
                scores = dict(zip(keys,(x@np.array(model['weights'])+model['bias']).tolist(),strict=True))
                part = dict(run=plan,scores=scores,seconds=perf_counter()-t)
                if file.exists():
                    import json
                    prev = json.loads(file.read_bytes())
                    require(prev['run']==plan and prev['scores']==scores,'Resume drift')
                    part = prev
                frozen.validate(part,plan,keys)
                sig = store(file,part)
                temp = marker.with_suffix('.pending')
                temp.write_text(sig)
                os.replace(temp,marker)
            frozen.validate(load(file,sig),plan,keys)
            hashes[name] = sig
            print('batch',name,len(keys),flush=True)
    print('predictions',store(block/'scores.json',dict(plan=plan,blocks=hashes)),flush=True)


def read(root,work,out,pin):
    folder = out/'local'
    index = load(folder/'scores.json',pin)
    plan = load(folder/'plan.json',index['plan'])
    manifest = load(out/'areas.json',plan['proposals'])
    require(plan['task']==identify(),'Wrong scoring model')
    fresh,cases,jobs,banks = schedule(root,work,out,manifest['seal'])
    require(fresh==manifest and index['blocks'].keys()==groups(manifest).keys(),'Stale proposal map')
    scores,elapsed = {},0.
    for name,keys in groups(manifest).items():
        data = load(folder/name,index['blocks'][name])
        frozen.validate(data,index['plan'],keys)
        scores.update(data['scores'])
        elapsed += data['seconds']
    require(scores.keys()==manifest['frames'].keys(),'Incomplete scores')
    for key,collection in manifest['assignments'].items():
        for i,proposal in enumerate(collection):
            proposal['local'] = scores[f'{key}/{i}']
    return cases,jobs,banks,manifest['assignments'],elapsed


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for name in ('root','work','out'):
        p.add_argument(name,type=Path)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument('--capture')
    group.add_argument('--areas')
    p.add_argument('--previous',type=Path)
    p.add_argument('--weights',type=Path)
    p.add_argument('--device',choices=['mps','cpu'],default='mps')
    args = p.parse_args()
    os.umask(0o077)
    paths = args.root.resolve(),args.work.resolve(),args.out.resolve()
    if args.capture:
        job,_,_,_ = schedule(*paths,args.capture)
        print('areas',len(job['frames']),store(paths[2]/'areas.json',job))
    else:
        require(args.previous and args.weights,'Need earlier model and local weights')
        infer(*paths,args.previous.resolve(),args.weights.resolve(),args.device,args.areas)
