"""Local-only dense smoke training. Freeze the checkpoint before any test inference."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import math
from pathlib import Path
from time import monotonic

import cv2
import numpy as np
import torch

from scripts.fire_fine_data import manifest
from scripts.fire_onset import lock, fingerprint, read, require, serialize
from scripts.fire_onset_rank import iou
from scripts import fire_plume_inputs as inputs, fire_plume_model as model

SEED = 870912
EPOCHS = 40
PRE = 12
STEPS = 56


def index(folder, rows):
    """Check references and order again before using any cached pixels."""
    config = read(folder/'settings.json')
    require(config['code']==inputs.file_sha(Path(inputs.__file__)) and
            config['ids']==[r['digest'] for r in rows], 'Changed source sequence')
    entries = read(folder/'index.json')
    require(len(rows)==len(entries), 'Incomplete image history')
    actual = {e['key']:e for e in entries}
    for group in inputs.partition(rows):
        for i,r in enumerate(group):
            item = actual[r['digest']]
            require(item['group']==r['group'] and item['stamp']==r['stamp'], 'Image clock changed')
            links = inputs.prior(group,i)
            if not links:
                require(item['state']=='history', 'Invalid missing reference')
            else:
                require(item['references']==[group[k]['digest'] for k in links] and
                        item['state'] in ('ok','registration'), 'Reference leak or changed order')
    require([i['key'] for i in entries]==config['ids'], 'Changed cache order')
    return entries


def labeled(root, cache, key):
    require(key in ('train','valid'), 'Evaluation data cannot select weights')
    rows = manifest(root/'烟羽专用训练/history',key)
    entries = index(cache/key,rows)
    chosen = [(r,e) for r,e in zip(rows,entries)
              if e['state']=='ok' and (r.get('box') or r['t']<0)]
    def get(pair):
        r,e = pair
        return (r,inputs.load(cache/key,e))
    with ThreadPoolExecutor(7) as pool:
        return list(pool.map(get,chosen))


def ensure_split(first, second):
    for col in ('site','event','digest','group'):
        require(not {x[col] for x in first}.intersection(x[col] for x in second),
                'Shared '+col+' across datasets')


def training_batch(data, rng):
    earliest, other, pre = data
    examples = []
    for collection,n in zip((earliest,other,pre),(6,6,PRE)):
        for i in rng.integers(0,len(collection),size=n):
            r,img = collection[i]
            examples.append(model.crop(img,r.get('box'),rng))
    x, y = zip(*examples)
    return np.stack(x),np.stack(y).astype(np.float32)


def make_batch(data, key):
    return training_batch(data,np.random.default_rng(key))


@torch.inference_mode()
def infer(net, samples, device):
    net.eval()
    answers = []
    for start in range(0,len(samples),6):
        images = np.stack(samples[start:start+6])
        answers.extend(model.peaks(net(model.prepare(images,device))))
    return answers


def calibrate(tagged, outputs):
    require(len(tagged)==len(outputs),'Incomplete validation')
    scores = [x['score'] for r,x in zip(tagged,outputs) if r['t']<0]
    require(len(scores)>=100,'Not enough pre-onset views')
    # Only prompts strictly above the highest validation background. This does
    # not estimate false alarms per day; it just sets a reproducible operating point.
    limit = max(scores)
    positives = [(r,x) for r,x in zip(tagged,outputs) if r.get('box')]
    overlap = [(r,iou(r['box'],x['box'])) for r,x in positives if x['score']>limit]
    hits = [r for r,value in overlap if value>=.5]
    return dict(limit=limit, negative=len(scores),positive=len(positives),
                alerts=len(overlap),hits=len(hits),first=sum(r['t']<=60 for r in hits),
                groups=len({r['group'] for r in hits}),
                utility=sum((2 if r['t']<=60 else 1)*(v + .5*(v>=.5) - .25*(v<.1))
                            for r,v in overlap))


def plan(cache,device):
    sources = [Path(__file__),Path(model.__file__),Path(inputs.__file__)]
    return dict(device=device,torch=str(torch.__version__),seed=SEED,epochs=EPOCHS,steps=STEPS,
                code={f.name:inputs.file_sha(f) for f in sources},
                data={key:inputs.file_sha(cache/key/'index.json') for key in ('train','valid')})


def save(dest, data):
    tmp = dest.with_suffix('.partial')
    torch.save(data,tmp)
    tmp.replace(dest)


def train(root, cache, out, device):
    cv2.setNumThreads(1)
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    protocol = plan(cache,device)
    lock(out/'protocol.json',protocol)
    if (out/'model.json').exists():
        frozen(out)
        print('Already frozen')
        return
    train_data, valid = [labeled(root,cache,k) for k in ('train','valid')]
    ensure_split([r for r,_ in train_data],[r for r,_ in valid])
    by = ([x for x in train_data if x[0]['box'] and x[0]['t']<=60],
          [x for x in train_data if x[0]['box'] and x[0]['t']>60],
          [x for x in train_data if x[0]['t']<0])
    print('train first, later, prior',*[len(x) for x in by],'valid',len(valid),flush=True)
    torch.manual_seed(SEED)
    net = model.Head().to(device)
    opt = torch.optim.AdamW(net.parameters(),lr=.0016,weight_decay=.015)
    checkpoint = out/'current.pt'
    result, best = [], None
    if checkpoint.exists():
        state = torch.load(checkpoint,map_location='cpu',weights_only=True)
        require(state['protocol']==protocol,'Checkpoint differs from training plan')
        net.load_state_dict(state['network'])
        opt.load_state_dict(state['optimizer'])
        result,best = state['progress'],state['best']
    with ThreadPoolExecutor(max_workers=5) as pool:
        for epoch in range(len(result)+1,EPOCHS+1):
            clock = monotonic()
            net.train()
            losses = []
            batches = [pool.submit(make_batch,by,SEED+epoch*STEPS+k) for k in range(STEPS)]
            for k in range(STEPS):
                frac = ((epoch-1)*STEPS+k)/(STEPS*EPOCHS)
                lr = .0016*min(.1+frac*24,.53+.47*math.cos(math.pi*frac))
                opt.param_groups[0]['lr'] = lr
                x,y = batches[k].result()
                batches[k] = None
                opt.zero_grad(set_to_none=True)
                loss = model.objective(net(model.prepare(x,device)),torch.from_numpy(y).to(device))
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(),5.)
                opt.step()
                losses.append(loss.detach())
            item = dict(epoch=epoch,loss=float(torch.stack(losses).mean().cpu()))
            require(math.isfinite(item['loss']),'Unstable training')
            if epoch%2==0:
                answers = infer(net,[img for _,img in valid],device)
                report = calibrate([r for r,_ in valid],answers)
                item.update(report=report)
                if not best or report['utility']>best['report']['utility']:
                    name = f'net-{epoch}.pt'
                    save(out/name,net.state_dict())
                    best = dict(weights=name,sha=inputs.file_sha(out/name),epoch=epoch,report=report,
                                validation=fingerprint(serialize(answers)))
            result.append(item)
            save(checkpoint,dict(network=net.state_dict(),optimizer=opt.state_dict(),progress=result,
                                 protocol=protocol,best=best))
            print(epoch,round(item['loss'],3),round(monotonic()-clock,1),
                  item.get('report',{}).get('hits','-'),best['epoch'] if best else '-',flush=True)
    lock(out/'training.json',result)
    lock(out/'model.json',dict(**best,protocol=fingerprint(serialize(protocol))))


def frozen(out):
    spec = read(out/'model.json')
    protocol = read(out/'protocol.json',spec['protocol'])
    for filename,expected in protocol['code'].items():
        require(inputs.file_sha(Path(__file__).with_name(filename))==expected, 'Changed training code')
    weight = (out/spec['weights']).resolve()
    require(weight.parent==out.resolve() and inputs.file_sha(weight)==spec['sha'],'Changed checkpoint')
    return spec


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('cache',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('--device',default='cpu',choices=('cpu','mps'))
    args = parser.parse_args()
    train(args.root,args.cache,args.out,args.device)
