"""Fit local smoke classifiers on disjoint, early archive samples. Never use the test votes for fitting."""
from pathlib import Path
import math

from scripts import fire_plume_pairs as pairs,fire_plume_vectors as vectors,fire_peak_score as evaluation
from scripts import fire_semantic_local as local
from scripts.fire_semantic_inputs import require,digest,store,load

RULE = dict(heads=['early','extended','difference'],background='closest comparable prior within 120s',
            three=evaluation.REQUIREMENTS['three'],cutoff=0.,ridge=local.RULE['ridge'],
            training_only=True,field_evidence=False,acceptance=False,publication=False)


def folds(plan):
    sites = {t['site'] for t in plan['triples']}
    require(len(sites)>=2,'Too few training stations')
    decisions,groups = {},{}
    for name,held in sorted(plan['blocked'].items()):
        removed = sorted(set(held)&sites)
        keep = [i for i,t in enumerate(plan['triples']) if t['site'] not in held]
        require(keep,'No disjoint pairs')
        k = digest(','.join(map(str,keep)).encode())
        groups[k] = dict(indices=keep,omitted=removed)
        decisions[name] = k
    return decisions,groups


def matrices(keys,base,labels,z):
    import numpy as np
    triples = np.stack([[z[f'train/{i:03d}/{j}'] for j in range(3)] for i in keys])
    structure = triples.reshape(-1,triples.shape[-1])
    tags = [True,False,False]*len(triples)
    fresh,middle,earlier = triples.transpose(1,0,2)
    yield 'early',structure,tags
    yield 'extended',np.concatenate([base,structure]),labels+tags
    yield 'difference',np.concatenate([fresh-middle,middle-earlier]),[True]*len(keys)+[False]*len(keys)


def reproduce(peaks,z,head):
    import numpy as np
    keys = sorted(k for k in z if k.startswith('seed/'))
    x = np.stack([z[k] for k in keys])
    labels = [k['smoke'] for k in head['training']]+[False]*len(head['hard'])
    w,b = local.fit(x,labels)
    require(len(x)==194 and np.allclose(w,head['weights'],atol=1.e-9,rtol=0.)
            and abs(b-head['bias'])<=1.e-9,'Prior fit drift')
    for prefix,pin,source,folder in [('now/',pairs.SCORES,'local/scores.json','local'),
                                    ('past/',pairs.PRIOR_SCORES,'changes.json','change')]:
        scores = {}
        for name,token in load(peaks/source,pin)['blocks'].items():
            require(Path(name).name==name,'Bad score reference')
            block = load(peaks/folder/name,token)['scores']
            require(scores.keys().isdisjoint(block),'Repeated region score')
            scores.update(block)
        require({prefix+k for k in scores}=={k for k in z if k.startswith(prefix)},'Missing reference')
        observed = np.stack([z[prefix+k] for k in scores])@w+b
        expected = np.asarray(list(scores.values()))
        require(np.max(abs(observed-expected))<1.e-5 and np.all((observed>=0)==(expected>=0)),
                'Replayed decision changed')
    return x,labels


def identity(token):
    return dict(features=token,policy=RULE,code=digest(Path(__file__).read_bytes()))


def train(paths,token):
    import numpy as np
    plan,head,_,_,z = vectors.read(paths,token)
    seed,labels = reproduce(paths[3],z,head)
    choices,groups = folds(plan)
    dest = paths[-1]/'models'
    dest.mkdir(exist_ok=True,mode=0o700)
    config = store(dest/'protocol.json',dict(identity=identity(token),numpy=np.__version__,
                   assignment=choices,groups=groups))
    blocks = {}
    for key,g in groups.items():
        weights = {}
        for task,x,y in matrices(g['indices'],seed,labels,z):
            w,b = local.fit(x,y)
            weights[task] = dict(weights=w.tolist(),bias=b,positives=sum(y),examples=len(y))
        blocks[key] = store(dest/(key+'.json'),dict(protocol=config,fold=key,heads=weights))
    print('models',len(groups)*len(RULE['heads']),'folds',len(groups),
          'seal',store(dest/'sealed.json',dict(protocol=config,blocks=blocks)))


def load_models(paths,pin):
    import numpy as np
    directory = paths[-1]/'models'
    index = load(directory/'sealed.json',pin)
    cfg = load(directory/'protocol.json',index['protocol'])
    token = cfg['identity']['features']
    require(cfg['identity']==identity(token),'Different model protocol')
    plan,_,regions,prior,z = vectors.read(paths,token)
    choices,groups = folds(plan)
    require(cfg['groups']==groups and cfg['assignment']==choices and index['blocks'].keys()==groups.keys(),
            'Fold assignment drift')
    models = {}
    for k in groups:
        block = load(directory/(k+'.json'),index['blocks'][k])
        require(block['fold']==k and block['protocol']==index['protocol']
                and sorted(block['heads'])==sorted(RULE['heads']),'Swapped local head')
        models[k] = {}
        for tag,data in block['heads'].items():
            x = np.asarray(data['weights'],dtype=np.float64)
            require(x.shape==(1536,) and np.isfinite(x).all() and math.isfinite(data['bias']),'Bad model')
            models[k][tag] = x,data['bias']
    return plan,regions,prior,z,{name:models[k] for name,k in choices.items()}


def clocked(cases):
    result = {}
    for view,series in evaluation.past.timeline(cases).items():
        for t,k,_ in series:
            result[k] = (view,t)
    return result


def reference(name,crop,prior,timeline):
    at = name.rsplit('/',1)[0]
    if name not in prior['history']:
        return None
    camera,stamp = timeline[at]
    order = []
    for k in prior['history'][name]:
        owner,source = k.split('|')
        other,then = timeline[source]
        require(owner==name and prior['requests'][k]['crop']==crop and other==camera
                and 2<=stamp-then<=180,'Unrelated or ineligible history')
        order.append((stamp-then,k))
    require(len(set(t for t,_ in order))==len(order),'Duplicate history time')
    eligible = bool(order and min(order)[0]<=120)
    require(prior['recent'][name] is eligible,'History coverage drift')
    return min(order)[1] if eligible else None


def predict(areas,cases,prior,z,models):
    decisions = {name:{} for name in ('existing','three','early','extended','difference','joint','either')}
    timeline = clocked(cases)
    details = {}
    for key,options in areas.items():
        anchor = evaluation.choose(options,'three',[])
        if anchor:
            decisions['three'][key] = anchor
        scene = key.rsplit('/',1)[0]
        weights = models[scene]
        proposals = {name:[] for name in RULE['heads']+['joint']}
        for i,option in enumerate(options):
            if sorted(option['values'])[-3]<RULE['three']:
                continue
            name = f'{key}/{i}'
            now = z['now/'+name]
            link = reference(name,option['box'],prior,timeline)
            values = {}
            for mode,(w,b) in weights.items():
                if mode=='difference' and not link:
                    continue
                data = now-z['past/'+link] if mode=='difference' else now
                values[mode] = float(data@w+b)
            if link:
                values['joint'] = min(values['extended'],values['difference'])
            details[name] = dict(values,seed=option['local'])
            for tag,s in values.items():
                proposals[tag].append(dict(option,local=s))
        for tag,group in proposals.items():
            picked = evaluation.choose(group,'three',[])
            if picked:
                decisions[tag][key] = picked
    decisions['either'] = {**decisions['difference'],**decisions['extended']}
    return decisions,details


def run(paths,pin):
    from scripts import fire_peak_rank
    root,work,previous,peaks,out = paths
    plan,regions,prior,z,models = load_models(paths,pin)
    require(plan==pairs.inventory(root,work,previous,peaks),'Training exclusions changed')
    cases,_,_,areas,_ = fire_peak_rank.read(root,work,peaks,pairs.SCORES)
    require(areas=={k:[dict(v,local=q['local']) for v,q in zip(regions['assignments'][k],values,strict=True)]
                    for k,values in areas.items()},'Changed region coordinates')
    chosen,details = predict(areas,cases,prior,z,models)
    return store(out/'predictions.json',dict(models=pin,code=identity(pin)['code'],chosen=chosen,regions=details))


if __name__=='__main__':
    p = vectors.parser()
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--fit')
    mode.add_argument('--predict')
    a = p.parse_args()
    paths = vectors.inputs(a)
    if a.fit:
        train(paths,a.fit)
    else:
        print('predictions',run(paths,a.predict))
