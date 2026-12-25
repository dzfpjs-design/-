"""Local matched-lag training. Freeze predictions before consulting reference times or boxes."""
from collections import Counter
from pathlib import Path

from scripts import fire_matched_background as data, fire_plume_folds as folds, fire_peak_score as score
from scripts.fire_semantic_inputs import digest, require, store, load

RULE = dict(gaps=[60,120],tolerance=1,cutoff=0.,third=folds.RULE['three'],
            ridge=folds.local.RULE['ridge'],heads=['change','appearance','start'],
            field_evidence=False,acceptance=False,publication=False)
CHECKS = ('early_history','old_change','change','appearance','start','both','first_change')


def bucket(age):
    """Handle integer timestamp jitter but never extend the history beyond 120 s."""
    return next((gap for gap in RULE['gaps'] if 0<age<=120 and abs(age-gap)<=RULE['tolerance']),None)


def features(task,now,prior):
    import numpy as np
    require(task in RULE['heads'],'Unknown training objective')
    change = now-prior
    return np.concatenate([now,change],axis=-1) if task=='appearance' else change


def train(keys,z,group,gap,task,plan):
    import numpy as np
    allowed = set(group['indices'])
    require(all(plan['triples'][j]['site'] not in group['omitted'] for j in allowed),
            'Training includes a held camera')
    indices = [j for j,t in keys if t==gap and j in allowed
               and (task!='start' or plan['triples'][j]['elapsed']<gap)]
    require(indices,'No eligible pairs')
    values = np.array([z[keys[i,gap]] for i in indices])
    require(values.ndim==3 and values.shape[1]==4,'Malformed matched exposures')
    now,prior,negative,earlier = values.transpose(1,0,2)
    x = np.concatenate([features(task,now,prior),features(task,negative,earlier)])
    y = [True]*len(indices)+[False]*len(indices)
    w,b = folds.local.fit(x,y)
    return dict(indices=indices,weights=w.tolist(),bias=b)


def binding(token):
    return dict(data=token,policy=RULE,models=data.MODELS,
                code=digest(Path(__file__).read_bytes()),training=digest(Path(folds.local.__file__).read_bytes()))


def fit(paths,token):
    plan = load(paths[-2]/'train-plan.json',data.PLAN)
    batches,groups = folds.folds(plan)
    keys,z = data.read(paths,token)
    folder = paths[-1]/'models'
    folder.mkdir(mode=0o700,exist_ok=True)
    protocol = store(folder/'protocol.json',dict(configuration=binding(token),batches=batches,groups=groups))
    blocks = {}
    for k,g in groups.items():
        heads = {str(gap):{t:train(keys,z,g,gap,t,plan) for t in RULE['heads']} for gap in RULE['gaps']}
        blocks[k] = store(folder/(k+'.json'),dict(fold=k,protocol=protocol,heads=heads))
    print('folds',len(groups),'heads',len(groups)*len(RULE['heads'])*len(RULE['gaps']))
    return store(folder/'sealed.json',dict(protocol=protocol,blocks=blocks))


def read(paths,pin,plan):
    import numpy as np
    folder = paths[-1]/'models'
    index = load(folder/'sealed.json',pin)
    protocol = load(folder/'protocol.json',index['protocol'])
    token = protocol['configuration']['data']
    batches,groups = folds.folds(plan)
    require(binding(token)==protocol['configuration'] and protocol['groups']==groups
            and protocol['batches']==batches and groups.keys()==index['blocks'].keys(),'Holdout drift')
    keys,z = data.read(paths,token)
    results = {}
    for k,g in groups.items():
        block = load(folder/(k+'.json'),index['blocks'][k])
        require(block['fold']==k and block['protocol']==index['protocol']
                and set(block['heads'])==set(map(str,RULE['gaps'])),'Swapped folds')
        heads = {}
        for seconds,models in block['heads'].items():
            gap = int(seconds)
            require(sorted(models)==sorted(RULE['heads']),'Missing head')
            heads[gap] = {}
            for task,record in models.items():
                require(record==train(keys,z,g,gap,task,plan),'Nonreproducible fit')
                heads[gap][task] = np.array(record['weights']),record['bias']
        results[k] = heads
    return {name:results[k] for name,k in batches.items()}


def decisions(detail):
    limit = RULE['cutoff']
    early = detail['early']>=limit
    eligible = [k for k in RULE['heads'] if detail[k]>=limit]
    if detail['difference']>=limit:
        eligible.append('old_change')
    if early:
        eligible.append('early_history')
        if 'change' in eligible:
            eligible.append('both')
        if 'start' in eligible:
            eligible.append('first_change')
    return eligible


def predict(areas,cases,prior,z,models,matched):
    timeline = folds.clocked(cases)
    coverage,all_scores = Counter(),{}
    choices = {name:{} for name in CHECKS}
    for key,options in areas.items():
        feed = key.split('/',1)[0]
        scene = key.rsplit('/',1)[0]
        groups = {k:[] for k in CHECKS}
        for j,item in enumerate(options):
            if sorted(item['values'])[-3]<RULE['third']:
                continue
            name = f'{key}/{j}'
            coverage[feed+'_opportunities']+=1
            link = folds.reference(name,item['box'],prior,timeline)
            if not link:
                continue
            age = timeline[key][1]-timeline[link.split('|')[1]][1]
            gap = bucket(age)
            if not gap:
                continue
            coverage[feed+'_'+str(gap)]+=1
            current,earlier = z['now/'+name],z['past/'+link]
            w,b = models[scene]['early']
            values = dict(early=float(current@w+b))
            w,b = models[scene]['difference']
            values['difference'] = float((current-earlier)@w+b)
            for task,(w,b) in matched[scene][gap].items():
                values[task] = float(features(task,current,earlier)@w+b)
            all_scores[name] = dict(link=link,age=age,gap=gap,values=values)
            for rule in decisions(values):
                field = {'early_history':'early','old_change':'difference',
                         'both':'early','first_change':'early'}.get(rule,rule)
                groups[rule].append(dict(item,local=values[field]))
        for rule,items in groups.items():
            picked = score.choose(items,'three',[])
            if picked:
                choices[rule][key] = picked
    return dict(choices=choices,coverage=dict(coverage),records=all_scores)


def run(paths,pin):
    root,work,_,peaks,_,out = paths
    plan,_,prior,z,old = folds.load_models(paths[:-1],data.MODELS)
    matched = read(paths,pin,plan)
    cases,_,_,areas,_ = score.rank.read(root,work,peaks,data.pairs.SCORES)
    result = predict(areas,cases,prior,z,old,matched)
    print('coverage',result['coverage'])
    return store(out/'decisions.json',dict(sealed=pin,code=digest(Path(__file__).read_bytes()),**result))


if __name__=='__main__':
    parser = data.parser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--fit')
    mode.add_argument('--predict')
    args = parser.parse_args()
    paths = data.paths(args)
    if args.fit:
        print('models',fit(paths,args.fit))
    else:
        print('decisions',run(paths,args.predict))
