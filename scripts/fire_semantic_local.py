"""Train on SAINetset only. Fit a local, two-scale linear head for fixed detector proposals."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import math
import os
from pathlib import Path
from time import perf_counter

from generic_agents.smoke_sequence import _box
from scripts import fire_semantic_probe as probe
from scripts.fire_semantic_inputs import digest, load, require, store
from scripts.fire_alert_video import checked

SOURCE = '2465bbbc0f976b2f8ddfd1c55b7df48eb5bcadaed31b6690c8341ed71fb58e4b'
RULE = dict(scales=[4,10], minimum=64, ridge=.1, cutoff=0., proposal=.20,
            negative='one matched random background per empty annotation',
            weights='equal class mass', classifier='centered ridge with intercept',
            training='SAINetset v8 only', field_evidence=False, acceptance=False, model_release=False)


def window(box, w, h, scale):
    require(_box(box) is not None and min(w,h)>0 and scale in RULE['scales'], 'Invalid window')
    x,y,u,v = box
    cx,cy = (x+u)*w/2,(y+v)*h/2
    side = min(w,h,max(RULE['minimum'],math.ceil(scale*max((u-x)*w,(v-y)*h))))
    left = max(0,min(w-side,round(cx-side/2)))
    top = max(0,min(h-side,round(cy-side/2)))
    return left,top,left+side,top+side


def sample(rows):
    import random
    rng = random.Random(1242026)
    ordered = sorted(rows,key=lambda v:v['digest'])
    marked = [v['box'] for v in ordered if v['box']]
    require(marked and len(marked)<len(ordered) and len({v['digest'] for v in ordered})==len(ordered),
            'Need distinct training pictures of both classes')
    pairs = []
    for r in ordered:
        box = r['box']
        if not box:
            a,b,c,d = rng.choice(marked)
            w,h = c-a,d-b
            x,y = rng.random()*(1-w),rng.random()*(1-h)
            box = [x,y,x+w,y+h]
        require(_box(box) is not None,'Invalid training annotation')
        pairs.append(dict(sha=r['digest'],file=r['file'],crop=box,smoke=bool(r['box'])))
    return pairs


def read(root, work, item):
    file = item['file']
    place = work if file.startswith('@/') else root
    path = place/file.removeprefix('@/')
    require(path.resolve()==path and path.is_relative_to(place) and path.stat().st_size<=32_000_000,
            'Untrusted photograph')
    return checked(path,item['sha'])


def signature(data):
    import cv2
    import numpy as np
    from PIL import Image
    with Image.open(BytesIO(data)) as img:
        require(0<img.width*img.height<=32_000_000,'Unexpected photograph size')
        img.draft('L',(64,64))
        thumb = np.asarray(img.convert('L').resize((32,32),Image.Resampling.BILINEAR),dtype=np.float32)
    low = cv2.dct(thumb)[:8,:8].ravel()[1:]
    return int.from_bytes(np.packbits(low>np.median(low)).tobytes(),'big'),thumb


def distinct(folder, root, work, training, requests, pool):
    import numpy as np
    signatures = {v['sha']:signature(read(folder,work,v)) for v in training}
    def screen(v):
        bits,thumb = signature(read(root,work,v))
        return [key for key,(prev,other) in signatures.items() if v['sha']==key or
                ((prev^bits).bit_count()<=8 and np.abs(thumb-other).mean()<=5)]
    matches = set()
    for found in pool.map(screen, requests.values()):
        matches.update(found)
    return matches


def patches(data, box):
    import numpy as np
    from PIL import Image
    with Image.open(BytesIO(data)) as img:
        require(0<img.width*img.height<=32_000_000,'Unexpected photograph size')
        rgb = img.convert('RGB')
    return [np.asarray(rgb.crop(window(box,*rgb.size,scale)).resize((384,384),Image.Resampling.BILINEAR))
            for scale in RULE['scales']]


def encoder(folder, device):
    import torch
    import numpy as np
    import hashlib
    from safetensors.torch import load_file
    from transformers import SiglipConfig, SiglipModel
    for name in ('config.json','model.safetensors'):
        with (folder/name).open('rb') as stream:
            require(hashlib.file_digest(stream,'sha256').hexdigest()==probe.FILES[name],'Wrong local encoder')
    net = SiglipModel(SiglipConfig.from_json_file(str(folder/'config.json')))
    net.load_state_dict(load_file(str(folder/'model.safetensors')),strict=True)
    net.eval().to(device)

    @torch.inference_mode()
    def embed(batch):
        x = torch.from_numpy(np.stack(batch)).permute(0,3,1,2).to(device=device,dtype=torch.float32)
        z = net.get_image_features(pixel_values=x/127.5-1)
        z = torch.nn.functional.normalize(z,dim=-1).cpu().numpy()
        require(np.isfinite(z).all() and len(z)==len(batch),'Bad features')
        n = len(RULE['scales'])
        return z.reshape(len(batch)//n,-1).astype('float64')/math.sqrt(n)
    return embed


def features(items, root, work, embed, pool):
    import numpy as np
    def decode(item):
        return patches(read(root,work,item),item['crop'])
    result = []
    for start in range(0,len(items),16):
        group = list(pool.map(decode, items[start:start+16]))
        result.append(embed([im for pair in group for im in pair]))
    return np.concatenate(result)


def fit(x, labels):
    import numpy as np
    require(x.ndim==2 and len(labels)==len(x) and np.isfinite(x).all() and
            all(type(y) is bool for y in labels) and len(set(labels))==2, 'Invalid fitting data')
    y = np.where(np.asarray(labels),1.,-1.)
    mass = np.array([.5/np.count_nonzero(y==group) for group in y])
    center = mass @ x
    scale = np.sqrt(mass*len(y))
    z = (x-center)*scale[:,None]
    alpha = np.linalg.solve(z@z.T + RULE['ridge']*np.eye(len(y)), y*scale)
    weights = z.T@alpha
    return weights, float(-center@weights)


def run(root, work, weights, device):
    import torch
    import numpy as np
    import transformers
    import PIL
    import cv2
    torch.set_num_threads(6)
    cv2.setNumThreads(1)
    folder = root/'多机位校准与夜间核验-0123/外部训练'
    training = load(folder/'images.json',SOURCE)
    require(training['training_only'] and not training['acceptance'] and not training['field_evidence'],
            'Wrong training sources')
    requests = load(work/'requests.json',probe.INPUT)
    dest = work/'local'
    dest.mkdir(mode=0o700,exist_ok=True)
    plan = store(dest/'plan.json',dict(source=SOURCE, policy=RULE, model=probe.MODEL,
                 revision=probe.REVISION, files=probe.FILES, code=digest(Path(__file__).read_bytes()),
                 device=device, input=probe.INPUT, versions=[torch.__version__,transformers.__version__,
                 np.__version__,PIL.__version__,cv2.__version__]))
    print('plan',plan,flush=True)
    with ThreadPoolExecutor(6) as pool:
        exclude = distinct(folder,root,work,[
            dict(sha=r['digest'],file=r['file']) for r in training['rows']],requests,pool)
        rows = sample([r for r in training['rows'] if r['digest'] not in exclude])
        labels = [v['smoke'] for v in rows]
        print('train',len(rows),sum(labels),'excluded',len(exclude),flush=True)
        embed = encoder(weights,device)
        x = features(rows,folder,work,embed,pool)
        params,bias = fit(x,labels)
        head = store(dest/'head.json',dict(plan=plan,training=rows,excluded=sorted(exclude),
                     bias=bias,weights=params.tolist()))
        print('head',head,flush=True)
        keys = sorted(k for k,v in requests.items() if v['crop'])
        ledger = {}
        for start in range(0,len(keys),128):
            part = keys[start:start+128]
            path = dest/f'{start:05d}.json'
            begin = perf_counter()
            batch = features([requests[k] for k in part],root,work,embed,pool)
            values = (batch@params+bias).tolist()
            pin = store(path,dict(head=head,scores=dict(zip(part,values,strict=True))))
            ledger[path.name] = pin
            if start%1024==0:
                print('scored',start+len(part),len(keys),round(perf_counter()-begin,2),flush=True)
        print('sealed',store(dest/'index.json',dict(plan=plan,head=head,files=ledger)),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','weights'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.weights.resolve(),args.device)
